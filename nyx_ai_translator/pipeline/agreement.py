"""Small source-side agreement hints for Arabic subtitle generation.

These hints do not identify speakers or analyze Arabic morphology.  They make
the user's fallback policy explicit on each English cue that can require human
agreement, while keeping grammatical number separate from gender.
"""

from __future__ import annotations

import re

from nyx_ai_translator.languages import normalize_language


_HUMAN_REFERENCE = re.compile(
    r"\b(?:i|i'm|i’ve|i'd|me|my|mine|myself|you|you're|you've|you'd|your|"
    r"yours|yourself|yourselves|he|he's|him|his|himself|she|she's|her|hers|"
    r"herself|we|we're|us|our|ours|ourselves|they|they're|them|their|theirs|"
    r"themselves|woman|women|girl|girls|female|lady|ladies|wife|wives|mother|"
    r"mothers|sister|sisters|daughter|daughters|queen|queens|actress|actresses|"
    r"man|men|boy|boys|male|gentleman|gentlemen|husband|husbands|father|"
    r"fathers|brother|brothers|son|sons|king|kings|actor|actors)\b",
    re.IGNORECASE,
)
_FEMININE_EVIDENCE = re.compile(
    r"\b(?:she|she's|her|hers|herself|woman|women|girl|girls|female|lady|"
    r"ladies|wife|wives|mother|mothers|sister|sisters|daughter|daughters|"
    r"queen|queens|actress|actresses)\b",
    re.IGNORECASE,
)
_MASCULINE_EVIDENCE = re.compile(
    r"\b(?:he|he's|him|his|himself|man|men|boy|boys|male|gentleman|gentlemen|"
    r"husband|husbands|father|fathers|brother|brothers|son|sons|king|kings|"
    r"actor|actors)\b",
    re.IGNORECASE,
)
_DUAL_EVIDENCE = re.compile(
    r"\b(?:both of you|you both|you two|the two of you|both)\b",
    re.IGNORECASE,
)
_PLURAL_EVIDENCE = re.compile(
    r"\b(?:all of you|you all|yourselves|we|we're|us|our|ours|ourselves|"
    r"they|they're|them|their|theirs|themselves)\b",
    re.IGNORECASE,
)
_SINGULAR_EVIDENCE = re.compile(
    r"\b(?:i|i'm|i’ve|i'd|me|my|mine|myself|yourself|he|he's|him|his|"
    r"himself|she|she's|her|hers|herself)\b",
    re.IGNORECASE,
)


def arabic_agreement_hint(text: str, source_language: str) -> dict[str, str] | None:
    """Return a compact per-cue Arabic agreement directive when safely useful."""

    if normalize_language(source_language).split("-")[0].casefold() != "en":
        return None
    visible = re.sub(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>", " ", text)
    if not _HUMAN_REFERENCE.search(visible):
        return None

    evidence: list[str] = []
    if _FEMININE_EVIDENCE.search(visible):
        evidence.append("female")
    if _MASCULINE_EVIDENCE.search(visible):
        evidence.append("male")
    evidence_label = ",".join(evidence) if evidence else "none"
    gender = (
        "resolve-each-referent-from-source; "
        f"explicit-evidence={evidence_label}; "
        "every-still-unknown-human=masculine"
    )

    numbers: list[str] = []
    if _SINGULAR_EVIDENCE.search(visible):
        numbers.append("singular")
    if _DUAL_EVIDENCE.search(visible):
        numbers.append("dual")
    if _PLURAL_EVIDENCE.search(visible):
        numbers.append("plural")
    number_evidence = ",".join(numbers) if numbers else "none"
    number = (
        "preserve-each-referent-from-source; "
        f"explicit-evidence={number_evidence}; never-collapse-dual-or-plural-to-singular"
    )

    return {"human_gender": gender, "grammatical_number": number}
