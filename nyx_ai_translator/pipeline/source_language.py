"""Run-level source-language resolution from user choice, metadata, and text."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any, Iterable

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import TranslationUnit


PLACEHOLDER_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}")
WEAK_TEXT_RE = re.compile(r"[^\w\u00C0-\uFFFF]+", re.UNICODE)
AUTO_VALUES = {"", "auto", "automatic", "detect", "und", "unknown"}


@dataclass(frozen=True)
class LanguageCandidate:
    code: str
    name: str
    confidence: float
    share: float


@dataclass(frozen=True)
class SourceLanguageResolution:
    requested: str
    resolved: str | None
    method: str
    confidence: float
    mixed: bool
    candidates: tuple[LanguageCandidate, ...] = ()
    sampled_unit_ids: tuple[str, ...] = ()
    metadata_language: str | None = None
    warnings: tuple[str, ...] = ()

    @property
    def provider_source(self) -> str:
        return self.resolved if self.resolved and not self.mixed else "auto"

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["provider_source"] = self.provider_source
        return data


def _visible_text(text: str) -> str:
    return " ".join(PLACEHOLDER_RE.sub(" ", text).split())


def representative_units(
    units: Iterable[TranslationUnit],
    *,
    max_units: int = 36,
    max_characters: int = 6000,
) -> list[TranslationUnit]:
    usable = [
        unit for unit in units
        if len(WEAK_TEXT_RE.sub("", _visible_text(unit.text))) >= 3
    ]
    if len(usable) <= max_units:
        selected = usable
    else:
        indexes = {
            round(position * (len(usable) - 1) / (max_units - 1))
            for position in range(max_units)
        }
        selected = [usable[index] for index in sorted(indexes)]
    out: list[TranslationUnit] = []
    total = 0
    for unit in selected:
        size = len(_visible_text(unit.text))
        if out and total + size > max_characters:
            break
        out.append(unit)
        total += size
    return out


@lru_cache(maxsize=1)
def default_detector() -> Any:
    try:
        from lingua import LanguageDetectorBuilder  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "Automatic source-language locking requires a compatible "
            "lingua-language-detector installation"
        ) from exc
    # Lingua's high-accuracy all-language detector can load very large models
    # and stall lower-memory desktops. Nyx aggregates representative cues, so
    # the compact model is both sufficient and dramatically lighter/faster.
    return (
        LanguageDetectorBuilder.from_all_languages()
        .with_low_accuracy_mode()
        .build()
    )


def _language_code(language: Any) -> str | None:
    iso = getattr(language, "iso_code_639_1", None)
    name = getattr(iso, "name", "")
    return str(name).lower() or None


def detect_unit_languages(
    units: Iterable[TranslationUnit],
    *,
    detector: Any | None = None,
) -> tuple[tuple[LanguageCandidate, ...], tuple[str, ...], bool]:
    sampled = representative_units(units)
    if not sampled:
        return (), (), False
    joined = "\n".join(_visible_text(unit.text) for unit in sampled)
    if len(WEAK_TEXT_RE.sub("", joined)) < 12:
        return (), tuple(unit.id for unit in sampled), False
    detector = detector or default_detector()
    weights: dict[str, int] = {}
    cue_counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for unit in sampled:
        fragment = _visible_text(unit.text)
        language = detector.detect_language_of(fragment)
        code = _language_code(language) if language else None
        if not code:
            continue
        weight = max(1, sum(character.isalpha() for character in fragment))
        weights[code] = weights.get(code, 0) + weight
        cue_counts[code] = cue_counts.get(code, 0) + 1
        names[code] = str(getattr(language, "name", code)).title()
    if not weights:
        detected = detector.detect_language_of(joined)
        code = _language_code(detected) if detected else None
        if code:
            weights[code] = max(1, sum(character.isalpha() for character in joined))
            names[code] = str(getattr(detected, "name", code)).title()
    total = sum(weights.values())
    if not total:
        return (), tuple(unit.id for unit in sampled), False
    ordered = sorted(weights.items(), key=lambda item: (-item[1], item[0]))
    candidates = tuple(
        LanguageCandidate(
            code=code,
            name=names.get(code, code),
            confidence=round(weight / total, 6),
            share=round(weight / total, 6),
        )
        for code, weight in ordered[:5]
    )
    # A single short cue in a related language is a common detector false
    # positive (notably Spanish vs Italian). Require material evidence across
    # multiple subtitle cues before switching the entire run to mixed Auto.
    mixed = any(
        cue_counts.get(code, 0) >= 2 and weight >= 12 and weight / total >= 0.15
        for code, weight in ordered[1:]
    )
    return candidates, tuple(unit.id for unit in sampled), mixed


def resolve_source_language(
    requested: str | None,
    units: Iterable[TranslationUnit],
    *,
    metadata_language: str | None = None,
    detector: Any | None = None,
) -> SourceLanguageResolution:
    requested_value = (requested or "auto").strip()
    normalized_requested = normalize_language(requested_value)
    if normalized_requested.casefold() not in AUTO_VALUES:
        return SourceLanguageResolution(
            requested=requested_value,
            resolved=normalized_requested,
            method="user",
            confidence=1.0,
            mixed=False,
        )

    metadata = normalize_language(metadata_language) if metadata_language else None
    if metadata and metadata.casefold() in AUTO_VALUES:
        metadata = None
    warnings: list[str] = []
    try:
        candidates, sampled_ids, mixed = detect_unit_languages(units, detector=detector)
    except RuntimeError as exc:
        candidates, sampled_ids, mixed = (), (), False
        warnings.append(str(exc))
    detected = candidates[0].code if candidates else None
    confidence = candidates[0].confidence if candidates else 0.0

    # Compact detection on short cues can alternate between scattered
    # minority guesses and a mixed result. Neither warrants locking a source.
    if not metadata and not mixed and len(candidates) >= 3 and confidence < 0.5:
        return SourceLanguageResolution(
            requested=requested_value, resolved=None, method="unresolved", confidence=confidence,
            mixed=False, candidates=candidates, sampled_unit_ids=sampled_ids, metadata_language=metadata,
            warnings=("No majority language in the sampled dialogue. Keeping Automatic.",),
        )
    if mixed:
        if metadata and metadata != detected:
            warnings.append(
                f"subtitle metadata suggests {metadata}, but sampled cues contain multiple languages"
            )
        return SourceLanguageResolution(
            requested=requested_value,
            resolved=detected or metadata,
            method="content-mixed",
            confidence=confidence,
            mixed=True,
            candidates=candidates,
            sampled_unit_ids=sampled_ids,
            metadata_language=metadata,
            warnings=tuple(warnings),
        )

    if metadata:
        if not detected:
            return SourceLanguageResolution(
                requested=requested_value,
                resolved=metadata,
                method="metadata",
                confidence=0.6,
                mixed=False,
                sampled_unit_ids=sampled_ids,
                metadata_language=metadata,
                warnings=tuple(warnings),
            )
        if detected == metadata:
            return SourceLanguageResolution(
                requested=requested_value,
                resolved=metadata,
                method="metadata+content",
                confidence=confidence,
                mixed=False,
                candidates=candidates,
                sampled_unit_ids=sampled_ids,
                metadata_language=metadata,
                warnings=tuple(warnings),
            )
        if confidence >= 0.75:
            warnings.append(
                f"subtitle metadata suggests {metadata}, but sampled content strongly suggests {detected}"
            )
            return SourceLanguageResolution(
                requested=requested_value,
                resolved=detected,
                method="content-overrode-metadata",
                confidence=confidence,
                mixed=False,
                candidates=candidates,
                sampled_unit_ids=sampled_ids,
                metadata_language=metadata,
                warnings=tuple(warnings),
            )
        warnings.append(
            f"subtitle metadata suggests {metadata}; content detection was inconclusive ({detected})"
        )
        return SourceLanguageResolution(
            requested=requested_value,
            resolved=metadata,
            method="metadata",
            confidence=0.6,
            mixed=False,
            candidates=candidates,
            sampled_unit_ids=sampled_ids,
            metadata_language=metadata,
            warnings=tuple(warnings),
        )

    return SourceLanguageResolution(
        requested=requested_value,
        resolved=detected,
        method="content" if detected else "unresolved",
        confidence=confidence,
        mixed=False,
        candidates=candidates,
        sampled_unit_ids=sampled_ids,
        warnings=tuple(warnings),
    )
