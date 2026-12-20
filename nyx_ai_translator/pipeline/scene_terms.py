"""Bind approved glossary senses to occurrences, never to similar dialogue."""

import hashlib
import json
from pathlib import Path
from typing import Any

from nyx_ai_translator.models import SubtitleDocument
from nyx_ai_translator.pipeline.glossary import approved_forms, pair_rank, read_glossary, select_glossary, term_pattern, visible_term_text


def bind_scene_terms(
    doc: SubtitleDocument, glossary: str | Path | None, source: Path, target: str, *,
    diagnostics=None, input_sha256="", selected=None, source_language="",
) -> str:
    for unit in doc.units:
        unit.tags.pop("__scene_terms__", None)
    if selected is None:
        selected = select_glossary(read_glossary(glossary), source_language, target)
    scoped = [e for e in selected if "cue_scope" in e] if isinstance(selected, list) else []
    if not scoped:
        return ""
    if len(scoped) > 512:
        raise ValueError("Use at most 512 scoped terms per glossary")
    source_hash = input_sha256 or hashlib.sha256(source.read_bytes()).hexdigest()
    bindings: dict[str, Any] = {}
    ranks: dict[tuple[str, str], tuple[int, int, int]] = {}
    conflicts = set()
    for e in scoped:
        scope = e["cue_scope"]
        if scope["source_sha256"] != source_hash:
            if diagnostics is not None:
                diagnostics["other_source_revision"] = diagnostics.get("other_source_revision",0)+1
            continue
        if scope["last"] > len(doc.units):
            raise ValueError("Scoped glossary range exceeds the source track")
        equiv = e["target_term"].strip()
        rank = (scope["first"] - scope["last"], *pair_rank(e))
        patterns = {form: term_pattern(form, exact=True) for form in approved_forms(e)}
        for unit in doc.units[scope["first"] - 1 : scope["last"]]:
            visible = visible_term_text(unit.text)
            for form,pattern in patterns.items():
                if not pattern.search(visible):
                    continue
                matches = bindings.setdefault(unit.id, {})
                key = (unit.id,form)
                if key in ranks:
                    if rank < ranks[key]:
                        continue
                    if rank == ranks[key] and matches[form] != equiv:
                        conflicts.add(key)
                        continue
                    if rank > ranks[key]:
                        conflicts.discard(key)
                ranks[key] = rank
                matches[form] = equiv
                if (
                    len(matches) > 16
                    or sum(len(k) + len(v) for k, v in matches.items()) > 2000
                ):
                    raise ValueError(
                        f"Too many approved terms for cue {unit.id}; narrow the glossary"
                    )
    if conflicts:
        raise ValueError("Conflicting approved scene terms at cue "+sorted(conflicts)[0][0])
    for u in doc.units:
        if u.id in bindings:
            u.tags["__scene_terms__"] = json.dumps(
                bindings[u.id], ensure_ascii=False, sort_keys=True
            )
    return (
        hashlib.sha256(
            json.dumps(bindings, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        if bindings
        else ""
    )
