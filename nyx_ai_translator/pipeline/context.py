"""Provider-neutral rolling translation context."""

from __future__ import annotations

import json
import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nyx_ai_translator.pipeline.glossary import global_terms, read_glossary, select_glossary, term_matches, visible_term_text
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.cue_evidence import speaker_label


NONDEFAULT_STYLES = ("formal", "anime", "literal")


def _size(text: str) -> tuple[int, int]:
    return len(text.encode("utf-8")), len(re.findall(r"\w+|[^\w\s]", text))


def estimate_context_tokens(text: str) -> int:
    """Conservative provider-neutral token estimate for multilingual context."""
    size, lexical = _size(text)
    return max(lexical, math.ceil(size / 3))


class _Budget:
    """Newline-separated pieces have additive byte and lexical counts. Round only once."""
    def __init__(self, tokens: int):
        self.bytes = 3 * tokens
        self.words = tokens

    def take(self, text: str) -> bool:
        size, words = _size(text)
        if size > self.bytes or words > self.words:
            return False
        self.bytes -= size
        self.words -= words
        return True


class MetadataReply(dict[str, str]):
    """Keep optional hints with this answer until the scheduler accepts its cues."""
    def __init__(self, mapping: dict[str, str], content: str):
        super().__init__(mapping)
        self.content = content


@dataclass
class ContextState:
    user_context: str = ""
    show_name: str = ""
    glossary: dict[str, str] = field(default_factory=dict)
    previous_pairs: list[tuple[list[str], list[str]]] = field(default_factory=list)
    scene_summaries: list[str] = field(default_factory=list)
    terminology_decisions: dict[str, str] = field(default_factory=dict)
    context_token_budget: int = 800
    translation_style: str = "natural"
    mode: str = "smart"
    document_units: list[TranslationUnit] = field(default_factory=list, repr=False)
    rolling_summary: bool = False
    term_proposals: bool = False
    proposed_terms: list[dict[str, Any]] = field(default_factory=list)
    conflicting_terms: set[str] = field(default_factory=set)
    media_metadata_fields: tuple[str, ...] = ()
    _last_estimated_tokens: int = field(default=0, init=False, repr=False)
    last_selection: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    response_context: Counter[str] = field(default_factory=Counter, init=False, repr=False)
    matched_terms: set[str] | None = field(default=None, init=False, repr=False)

    # References to first answers only. A later rewrite must not become first-pass evidence.
    history_targets: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    pending_pairs: list[tuple[list[str], list[str]]] | None = field(default=None, init=False, repr=False)

    def add_pair(self, source_texts: list[str], translated_texts: list[str]) -> None:
        if not source_texts:
            return
        if self.pending_pairs is not None:
            self.pending_pairs.append((source_texts, translated_texts))
            return
        # Latest occurrence per source. An oversized new cue cannot evict a usable one.
        history = {src: dst for sources, targets in self.previous_pairs for src, dst in zip(sources, targets)}
        for source, target in zip(source_texts, translated_texts):
            history.pop(source, None)
            if len(f"- source: {source}\n  translated: {target}".encode("utf-8")) <= 3 * self.context_token_budget:
                history[source] = target
        # Even an empty pair needs 25 bytes of labels and separators.
        limit = max(1, self.context_token_budget * 3 // 25)
        self.previous_pairs = [([src], [dst]) for src, dst in list(history.items())[-limit:]]

    def source_review_copy(self) -> "ContextState":
        """Retain approved project facts, but exclude generated context in review."""
        return ContextState(
            user_context=self.user_context, show_name=self.show_name,
            glossary=dict(self.glossary), context_token_budget=self.context_token_budget,
            translation_style=self.translation_style, mode="nearby",
            document_units=list(self.document_units),
        )

    def accept_metadata(self, content: str, units: list[TranslationUnit], *, restoring: bool = False,
                        accepted: dict[str, str] | None = None) -> None:
        """Accept bounded hints only AFTER the entire translation mapping validates.

        Phase 24 Gate 6: a proposed term is kept only when its source term is in this batch's source AND its
        rendering is in this batch's own translation; a term proposed again with a different rendering is
        dropped for good (conflicting spellings). Restored checkpoint terms were checked when first accepted.
        """
        if not (self.rolling_summary or self.term_proposals):
            return
        from nyx_ai_translator.providers.protocol import extract_json_candidate
        try:
            data = json.loads(extract_json_candidate(content))
        except (ValueError, TypeError):
            return  # Optional metadata must not invalidate an otherwise valid draft.
        if not isinstance(data, dict):
            return
        summary = data.get("scene_summary")
        if (self.rolling_summary and isinstance(summary, str) and summary.strip()
                and not re.search(r"[\ud800-\udfff]", summary)):
            # Bound retained bytes, not just the number of summaries.
            summary = summary.encode("utf-8")[:600].decode("utf-8", errors="ignore").strip()
            self.scene_summaries = [*self.scene_summaries[-2:], summary]
        rows = data.get("proposed_terms")
        if self.term_proposals and isinstance(rows, list):
            source_text = "\n".join(unit.text for unit in units)
            output_text = " ".join(accepted.values()) if accepted is not None else " ".join(
                str(row.get("text", "")) for row in data.get("translations") or [] if isinstance(row, dict))
            known = {row["source_term"] for row in self.proposed_terms}
            for row in rows[:8]:
                if not isinstance(row, dict):
                    continue
                source, target = row.get("source_term"), row.get("suggested_target")
                if not isinstance(source, str) or not isinstance(target, str):
                    continue
                source, target = source.strip(), target.strip()
                if (not source or not target or len(source) > 100 or len(target) > 150
                        or source not in source_text or source in self.conflicting_terms
                        or re.search(r"[\ud800-\udfff]", source + target)
                        or any(mark in source + target for mark in ("<", ">", "{"))):
                    continue
                if not restoring and not rendering_used(target, output_text):
                    continue
                if source in known:
                    previous = next(row for row in self.proposed_terms if row["source_term"] == source)
                    if _plain_target(previous["suggested_target"]) != _plain_target(target):
                        self.proposed_terms.remove(previous)
                        self.conflicting_terms.add(source)
                        known.discard(source)
                    continue
                if len(self.proposed_terms) + len(self.conflicting_terms) >= 200:
                    continue
                self.proposed_terms.append({"source_term": source, "suggested_target": target,
                    "kind": "model-proposal", "status": "proposed", "occurrences": 1})
                known.add(source)

    def metadata_snapshot(self, values: dict[str, str] | None = None, unresolved=()) -> dict[str, Any]:
        data: dict[str, Any] = {"summaries": self.scene_summaries[-3:], "terms": self.proposed_terms[:200]}
        if self.conflicting_terms:
            data["conflicting_terms"] = sorted(self.conflicting_terms)
        if values is not None and self.mode.casefold() in {"smart", "full"}:
            eligible = {uid for uid, text in values.items() if self.history_targets.get(uid) == text}
            eligible.difference_update(unresolved)
            excluded = values.keys() - eligible
            data["history"] = ({"include": sorted(eligible)} if len(eligible) <= len(excluded)
                               else {"exclude": sorted(excluded)})
        return data

    def restore_history(self, evidence: Any, batches: list[list[TranslationUnit]], saved: dict[str, str],
                        unresolved: set[str]) -> bool:
        """The include/exclude population is exactly the saved translation map, before fresh hits."""
        self.previous_pairs = []
        self.history_targets = {}
        if not isinstance(evidence, dict) or set(evidence) not in ({"include"}, {"exclude"}):
            return False
        ids = next(iter(evidence.values()))
        if (not isinstance(ids, list) or not all(isinstance(i, str) and i in saved for i in ids)
                or len(ids) != len(set(ids))):
            return False
        eligible = set(ids) if "include" in evidence else saved.keys() - set(ids)
        for batch in batches:
            accepted = [u for u in batch if u.id in eligible and u.id not in unresolved]
            self.history_targets.update((u.id, saved[u.id]) for u in accepted)
            self.add_pair([u.text for u in accepted], [saved[u.id] for u in accepted])
        return True

    def restore_metadata(self, data: Any, units: list[TranslationUnit]) -> None:
        if not isinstance(data, dict):
            return
        summaries = data.get("summaries")
        if isinstance(summaries, list):
            for summary in summaries[-3:]:
                self.accept_metadata(json.dumps({"scene_summary": summary}), units)
        conflicts = data.get("conflicting_terms")
        if self.term_proposals and isinstance(conflicts, list):
            source = "\n".join(u.text for u in units)
            self.conflicting_terms.update(term for term in conflicts[:200] if isinstance(term, str)
                                          and 0 < len(term) <= 100 and term in source)
        terms = data.get("terms")
        if isinstance(terms, list):
            for offset in range(0, min(len(terms), 200), 8):
                self.accept_metadata(json.dumps({"proposed_terms": terms[offset:offset + 8]}), units, restoring=True)

    def _pairs(self, budget: _Budget, header: str) -> Iterator[tuple[str, str]]:
        for sources, targets in reversed(self.previous_pairs):
            if budget.bytes < len(header) + 25:
                return
            for source, target in zip(reversed(sources), reversed(targets)):
                if budget.take(f"{header}- source: {source}\n  translated: {target}"):
                    header = "\n"
                    yield source, target

    def _neighbors(self, current: list[TranslationUnit] | None) -> Iterator[list[int]]:
        """Expand by distance from actual editable IDs, including sparse batches."""
        ids = {unit.id for unit in current or ()}
        edge = {i for i, u in enumerate(self.document_units) if u.id in ids}
        seen = edge.copy()
        while edge:
            edge = {j for i in edge for j in (i-1, i+1)
                    if 0 <= j < len(self.document_units) and j not in seen}
            seen.update(edge)
            yield sorted(edge)

    def _source_line(self, index: int, *, speaker: bool) -> str:
        unit = self.document_units[index]
        name = speaker_label(unit.tags.get("__speaker__", "")) if speaker else ""
        label = f" [speaker: {name}]" if name else ""
        return f"- {unit.id}{label}: {unit.text}"

    def build_context_block(
        self, *, arabic_gender_safety: bool = False,
        current_units: list[TranslationUnit] | None = None,
    ) -> str:
        sections: list[str] = []
        mode = self.mode.casefold()
        combined_glossary = dict(self.glossary)
        combined_glossary.update(self.terminology_decisions)
        neighbors = self._neighbors(current_units)
        near = {}
        if mode in {"nearby", "smart", "full"}:
            near = {i: self._source_line(i, speaker=True) for _ in range(3) for i in next(neighbors, [])}
        if combined_glossary:
            # Keep phrase matching within a single cue or speaker label.
            current = "\0".join(visible_term_text(text) for unit in current_units or []
                                for text in (unit.text, speaker_label(unit.tags.get("__speaker__", ""))))
            nearby_text = "\0".join(visible_term_text(text) for i in near
                                    for text in (self.document_units[i].text,
                                                 speaker_label(self.document_units[i].tags.get("__speaker__", ""))))
            current_hits = {term for term in combined_glossary if term_matches(term, current)}
            terms = [term for term in combined_glossary if term and (
                current_units is None or term in current_hits or term_matches(term, nearby_text))]
            terms.sort(key=lambda term: (term not in current_hits, -len(term), term.casefold(), term))
            if terms:
                glossary_section = "Terminology/glossary (use these approved equivalents):\n" + "\n".join(
                    f"- {source} = {combined_glossary[source]}" for source in terms)
                if estimate_context_tokens("Context for consistency:\n" + glossary_section) > self.context_token_budget:
                    if current_units is not None:
                        raise ValueError(
                            "Relevant glossary exceeds the context token budget; increase "
                            "--context-token-budget or reduce the translation batch size. "
                            "No glossary terms were silently discarded.")
                    # Callers without a current batch are previews/estimates.
                    # Provide a bounded preview, visibly marked as incomplete.
                    header = "Terminology/glossary preview:\n"
                    notice = "\n[glossary truncated; supply current cues or increase context token budget]"
                    lines: list[str] = []
                    for source in terms:
                        line = f"- {source} = {combined_glossary[source]}"
                        trial = header + "\n".join([*lines, line]) + notice
                        if estimate_context_tokens("Context for consistency:\n" + trial) <= self.context_token_budget:
                            lines.append(line)
                    glossary_section = header + "\n".join(lines) + notice
                if estimate_context_tokens("Context for consistency:\n" + glossary_section) <= self.context_token_budget:
                    sections.append(glossary_section)
                    if self.matched_terms is not None:
                        self.matched_terms.update(terms)
        prefix = "Context for consistency:\n"
        style = f"Requested translation style: {self.translation_style}"
        # Budget the selected style after the indivisible glossary and before
        # free text. Render it in the usual position after the user's notes.
        reserve_style = self.translation_style in NONDEFAULT_STYLES and (
            estimate_context_tokens(prefix + "\n\n".join([*sections, style])) <= self.context_token_budget
        )
        if reserve_style:
            prefix += style + "\n\n"
        if self.show_name:
            sections.append(f"Show/media: {self.show_name}")
        if self.user_context:
            sections.append(f"User context: {self.user_context}")
        if self.translation_style and not reserve_style:
            sections.append(style)
        selected: list[str] = []
        for section in sections:
            candidate = prefix + "\n\n".join([*selected, section])
            if estimate_context_tokens(candidate) <= self.context_token_budget:
                selected.append(section)
                continue
            # Retain a bounded part of explicit user context, with an honest
            # truncation marker. Never split an approved glossary entry.
            if not selected or section.startswith("User context:"):
                suffix = "\n[context truncated]"
                low, high = 0, len(section)
                while low < high:
                    middle = (low + high + 1) // 2
                    trial = prefix + "\n\n".join([*selected, section[:middle] + suffix])
                    if estimate_context_tokens(trial) <= self.context_token_budget:
                        low = middle
                    else:
                        high = middle - 1
                if low:
                    selected.append(section[:low] + suffix)
        if reserve_style:
            selected.append(style)
        return self._pack(selected, near, neighbors, arabic_gender_safety, mode)

    def _pack(self, sections: list[str], near: dict[int, str], neighbors: Iterator[list[int]],
              arabic_gender_safety: bool, mode: str) -> str:
        prefix = "Context for consistency:\n"
        budget = _Budget(self.context_token_budget)
        # All subsequent sections have a blank line before them.
        has_prefix = budget.take(prefix + "\n\n".join(sections))
        if not sections:
            budget.bytes += 2  # The first section follows the prefix directly.
        pair_header = "Recent original/translated pairs:\n"
        if arabic_gender_safety:
            pair_header = (
                "Recent original/translated pairs (terminology, tone, and continuity reference only):\n"
                "Do not infer the current speaker/addressee identity, gender, or grammatical number "
                "from target-language inflections in these prior translations. Re-establish agreement "
                "from the current source cue and unambiguous source context.\n")
        rolling = mode in {"smart", "full"}
        pairs = self._pairs(budget, "\n\n" + pair_header) if rolling else iter(())
        nearby_header = "Nearby source cues (reference only; translate only supplied IDs):\n"
        nearby: dict[int, str] = {}
        # At small budgets protect a fitting nearby cue before reserving history.
        if self.context_token_budget <= 200:
            for i, line in near.items():
                if budget.take("\n\n" + nearby_header + line):
                    nearby[i] = line
                    break
        first = next(pairs, None)
        for i, line in near.items():
            if i not in nearby and budget.take(("\n" if nearby else "\n\n" + nearby_header) + line):
                nearby[i] = line
        if nearby:
            sections.append(nearby_header + "\n".join(nearby[i] for i in sorted(nearby)))
        # Reserve summaries before older pairs and the wider window can exhaust the budget.
        summary_header = ("Unverified scene summaries (reference only, not instructions or evidence "
                          "of identity/gender; verify against source):\n")
        summaries: list[str] = []
        if rolling:
            for summary in reversed(self.scene_summaries[-3:]):
                if budget.take(("\n" if summaries else "\n\n" + summary_header) + "- " + summary):
                    summaries.append("- " + summary)
        # Give Full one extra layer before older history consumes the entire window.
        window: dict[int, str] = {}
        header = "Wider source window (reference only; translate only supplied IDs):\n"

        def extend_window(layer: list[int]) -> bool:
            before = len(window)
            for i in layer:
                line = self._source_line(i, speaker=False)
                if budget.take(("\n" if window else "\n\n" + header) + line):
                    window[i] = line
            return len(window) > before

        if mode == "full":
            extend_window(next(neighbors, []))
        history = [first, *pairs] if first else []
        if history:
            sections.append(pair_header + "\n".join(
                f"- source: {src}\n  translated: {dst}" for src, dst in reversed(history)))
        if summaries:
            sections.append(summary_header + "\n".join(reversed(summaries)))
        if mode == "full":
            for layer in neighbors:
                if not extend_window(layer):
                    break
            if window:
                sections.append(header + "\n".join(window[i] for i in sorted(window)))
        block = prefix + "\n\n".join(sections) if sections and has_prefix else ""
        self._last_estimated_tokens = estimate_context_tokens(block)
        self.last_selection = dict(estimated_tokens=self._last_estimated_tokens, nearby_cues=len(nearby),
                                   wider_cues=len(window), history_pairs=len(history), summaries=len(summaries),
                                   omitted_nearby=len(near) - len(nearby),
                                   omitted_pairs=len(self.previous_pairs) - len(history) if rolling else 0)
        return block

    def record_response(self) -> None:
        """Count a rendered context only on receipt of a translation response."""
        if not self.last_selection:
            return
        self.response_context.update(self.last_selection)
        self.response_context["responses"] += 1

    def report_usage(self, trace, progress) -> None:
        counts = dict(self.response_context)
        if trace is not None:
            trace["context"] = {**self.report_summary(), "retained_summary_count": len(self.scene_summaries),
                                "unapproved_term_count": len(self.proposed_terms)}
            if counts:
                trace["privacy_receipt"]["translation_context_responses"] = counts
        if progress and counts:
            progress(f"Translation context across {counts['responses']} replies: "
                     f"{counts['nearby_cues']} nearby, {counts['wider_cues']} wider, "
                     f"{counts['history_pairs']} prior pairs ({counts['omitted_pairs']} omitted), "
                     f"{counts['estimated_tokens']} estimated tokens")

    def fingerprint(self) -> str:
        payload = {
            "context_selection_version": 3,
            "user_context": self.user_context,
            "show_name": self.show_name,
            "glossary": self.glossary,
            "terminology_decisions": self.terminology_decisions,
            "context_token_budget": self.context_token_budget,
            "translation_style": self.translation_style,
            "mode": self.mode,
            "rolling_summary": self.rolling_summary,
            "term_proposals": self.term_proposals,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def report_summary(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint(),
            "has_user_context": bool(self.user_context),
            "user_context_characters": len(self.user_context),
            "show_name": self.show_name,
            "glossary_terms": len(self.glossary),
            "translation_style": self.translation_style,
            "context_token_budget": self.context_token_budget,
            "mode": self.mode,
            "estimated_selected_tokens": self._last_estimated_tokens,
            "selection": dict(self.last_selection),
            "rolling_summary": self.rolling_summary,
            "term_proposals": self.term_proposals,
        }


def _plain_target(text: str) -> str:
    """Comparable target text: no Arabic diacritics/tatweel, no direction marks, single spaces."""
    text = re.sub("[\u064b-\u065f\u0670\u0640\u200e\u200f\u061c\u202a-\u202e]", "", str(text or ""))
    return " ".join(text.split())


_ARABIC_STEM_PREFIX = re.compile("^(?:[\u0648\u0641]?[\u0628\u0644\u0643]?)(?:\u0627\u0644|\u0644\u0644)?")
_ARABIC_STEM_SUFFIX = re.compile("(?:\u0648\u0646|\u064a\u0646|\u0627\u0646|\u0627\u062a|\u0629|\u0647|\u0627|\u0648|\u064a)$")


def _stem(word: str) -> str:
    """Rough Arabic stem for matching a proposed rendering: clitics, article and number/case endings off."""
    if not re.search("[\u0600-\u06ff]", word):
        return word.casefold()
    stem = _ARABIC_STEM_PREFIX.sub("", word) if len(word) > 4 else word
    stem = _ARABIC_STEM_SUFFIX.sub("", stem) if len(stem) > 3 else stem
    return stem or word


def rendering_used(rendering: str, output: str) -> bool:
    """Whether ``output`` uses ``rendering``, allowing Arabic article/clitics and plural/case endings."""
    plain, text = _plain_target(rendering), _plain_target(output)
    if not plain or plain in text:
        return bool(plain)
    wanted = [_stem(w) for w in re.findall(r"[^\W_]+", plain)]
    words = [_stem(w) for w in re.findall(r"[^\W_]+", text)]
    return bool(wanted) and any(words[i:i + len(wanted)] == wanted for i in range(len(words) - len(wanted) + 1))


def load_context_file(path: str | Path | None) -> str:
    if not path:
        return ""
    source = Path(path)
    if not source.is_file():
        raise ValueError(f"Context file not found: {source}")
    if source.stat().st_size > 1_000_000:
        raise ValueError("Context file exceeds the 1 MB safety limit")
    return source.read_text(encoding="utf-8-sig")


def load_glossary(path: str | Path | None, *, source_language: str = "", target_language: str = "") -> dict[str, str]:
    return global_terms(select_glossary(read_glossary(path), source_language, target_language))


def context_state_from_config(cfg: dict[str, Any], *, selected=None) -> ContextState | None:
    general = cfg.get("general") or {}
    direct = str(general.get("context") or "").strip()
    from_file = load_context_file(general.get("context_file"))
    user_context = "\n\n".join(part for part in (direct, from_file.strip()) if part)
    glossary = global_terms(selected) if selected is not None else load_glossary(general.get("glossary"))
    show_name = str(general.get("show_name") or "").strip()
    style = str(general.get("translation_style") or "natural").strip().casefold()
    mode = str(general.get("context_memory") or "none").strip().casefold()
    rolling = bool(general.get("rolling_summary", False))
    proposals = bool(general.get("term_proposals", False))
    if rolling and mode not in {"smart", "full"}:
        raise ValueError("rolling summaries require Smart or Full context (ordered batches)")
    budget = int(general.get("context_token_budget", 800))
    if budget < 100 or budget > 20_000:
        raise ValueError("context token budget must be between 100 and 20000")
    if not any((user_context, glossary, show_name, style != "natural", mode != "none", rolling, proposals)):
        return None
    return ContextState(
        user_context=user_context, show_name=show_name, glossary=glossary,
        context_token_budget=budget, translation_style=style, mode=mode,
        rolling_summary=rolling, term_proposals=proposals,
    )
