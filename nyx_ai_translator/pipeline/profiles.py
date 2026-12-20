"""Target-language translation profiles independent of provider adapters."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

from nyx_ai_translator.languages import normalize_language


@dataclass(frozen=True)
class TargetProfile:
    name: str
    target_languages: tuple[str, ...]
    prompt_rules: tuple[str, ...]
    qa_profile: str
    repair_profile: str | None = None
    arabic_gender_mode: str = "off"
    formality: str = "default"
    language: str = ""

    def prompt_block(self) -> str:
        rules = list(self.prompt_rules)
        if self.name == "arabic-media" and self.arabic_gender_mode == "strict":
            rules.extend(ARABIC_GENDER_STRICT_RULES)
        rule = formality_rule(self.language, self.formality)
        if rule:
            rules.append(rule)
        if not rules:
            return ""
        return "Target-language profile: " + self.name + "\n" + "\n".join(
            f"- {rule}" for rule in rules
        )

    def as_dict(self, *, generation_enforced: bool | None = None) -> dict[str, Any]:
        data = asdict(self)
        if generation_enforced is not None:
            data["generation_enforced"] = generation_enforced
        return data


UNIVERSAL_PROFILE = TargetProfile(
    name="universal",
    target_languages=(),
    prompt_rules=(),
    qa_profile="universal",
)

ARABIC_MEDIA_PROFILE = TargetProfile(
    name="arabic-media",
    target_languages=("ar",),
    prompt_rules=(
        "Use Modern Standard Arabic and Arabic punctuation unless context explicitly requests dialect. "
        "Translate ordinary words, rather than copying their Latin spelling or transliterating them.",
        "Write personal and place names consistently in Arabic script. Use surrounding cues to distinguish "
        "the speaker from the addressee and preserve pronoun agreement.",
        # Phase 23 F11: models defaulted to the dual for a group of five listeners.
        "When the source leaves number unclear, decide from the scene whether one, two or more listeners are "
        "addressed: use the dual only when exactly two listeners are clearly addressed; when a group is present "
        "or was just mentioned, use the plural, feminine only for an established all-female group.",
    ),
    qa_profile="arabic-media",
    repair_profile="arabic-media",
)

ARABIC_GENDER_STRICT_RULES = (
    "Resolve Arabic grammatical number (singular, dual, or plural) independently from gender; never change the source number merely to apply a gender default.",
    "For each current cue, use feminine human agreement only when the current source cue, explicit user context, or an unambiguous continuation about the same referent establishes that person as female; a prior Arabic feminine form is not evidence by itself.",
    "When a human speaker, addressee, or referent remains gender-ambiguous, use masculine agreement for that cue even if an earlier nearby cue was feminine; reset rather than carrying feminine agreement across an uncertain role or speaker change.",
    "Use surrounding source cues to preserve clearly established kinship, titles, relationships, and pronoun reference without treating gender as a persistent scene-wide default.",
)

# Phase 24 Gate 9: short per-language rules written by Nyx (not copied), chosen by "auto" only.
def _language_profile(name: str, language: str, *rules: str) -> TargetProfile:
    return TargetProfile(name=name, target_languages=(language,), prompt_rules=rules, qa_profile="universal",
                         language=language)


LANGUAGE_PROFILES = {
    "de": _language_profile(
        "german-media", "de",
        "Second-person address can be du, ihr or Sie. Choose du or Sie from the relationship shown (family, friends, "
        "children: du; strangers, superiors, officials: Sie) and keep each pair's choice until the relationship changes.",
        "Decide singular or plural address from the scene; make articles, adjectives and pronouns agree with "
        "the person meant.",
        "Use German quotation marks („…“) when quoting and write compound nouns as one word.",
    ),
    "fr": _language_profile(
        "french-media", "fr",
        "Second-person address can be tu or vous. Choose from the relationship shown and keep each pair's choice; use "
        "vous for several listeners.",
        "Make past participles and adjectives agree with a speaker's or listener's gender only when the scene "
        "establishes it; otherwise prefer wording that does not mark gender.",
        "Follow French punctuation: a space before ? ! : ; and guillemets « » for quotes.",
    ),
    "es": _language_profile(
        "spanish-media", "es",
        "Use neutral Spanish understood across regions unless the context names a variety. Second-person address can be "
        "tú, usted, ustedes (or vosotros only when the context asks for Spain's usage).",
        "Choose tú or usted from the relationship shown and keep each pair's choice.",
        "Make adjectives and participles agree with the person's known gender; open questions and exclamations "
        "with ¿ and ¡.",
    ),
    "ru": _language_profile(
        "russian-media", "ru",
        "Second-person address can be ты or вы; choose from the relationship shown and keep each pair's choice; вы for "
        "several listeners.",
        "Past-tense verbs and short adjectives agree with the gender of the speaker or subject: take it from "
        "names, the cast or the scene; when unknown, prefer wording that avoids marking it rather than guessing.",
        "Use «ёлочки» quotation marks.",
    ),
    "he": _language_profile(
        "hebrew-media", "he",
        "Hebrew second-person forms mark the listener's gender and number (אתה, את, אתם, אתן): decide from the "
        "scene and keep the same listener consistent; when unclear use the masculine, as Hebrew convention does.",
        "First-person present-tense verbs and adjectives mark the speaker's gender; use the speaker's known gender.",
        "Write without niqqud, translate ordinary words, and write names in Hebrew script consistently.",
    ),
}

FORMALITY_LEVELS = ("default", "more", "less")
# Formal / informal second person per language that has a T-V distinction.
T_V_FORMS = {
    "de": ("Sie", "du"), "fr": ("vous", "tu"), "es": ("usted", "tú"), "it": ("Lei", "tu"),
    "pt": ("o senhor / a senhora", "você / tu"), "ru": ("вы", "ты"), "uk": ("ви", "ти"), "pl": ("Pan / Pani", "ty"),
    "cs": ("vy", "ty"), "nl": ("u", "je / jij"), "tr": ("siz", "sen"), "ro": ("dumneavoastră", "tu"),
    "el": ("εσείς", "εσύ"), "hu": ("Ön / maga", "te"), "sv": ("ni", "du"), "fa": ("شما", "تو"),
}


def formality_level(general: dict[str, Any]) -> str:
    level = str(general.get("formality") or "default").strip().casefold()
    if level not in FORMALITY_LEVELS:
        raise ValueError("general.formality must be default, more or less")
    return level


def configured_profile(general: dict[str, Any], target: str) -> TargetProfile:
    profile = resolve_target_profile(str(general.get("target_profile", "auto")), target)
    return replace(with_arabic_gender_mode(profile, str(general.get("arabic_gender_mode", "off"))),
                   formality=formality_level(general))


def formality_rule(language: str, level: str) -> str:
    """One prompt rule for a non-default formality; a soft register rule for languages without T-V."""
    if level not in FORMALITY_LEVELS:
        raise ValueError("formality must be default, more or less")
    if level == "default":
        return ""
    code = normalize_language(language or "").casefold().split("-", 1)[0]
    forms = T_V_FORMS.get(code)
    if forms and level == "more":
        return (f"Formality: prefer the formal address ({forms[0]}) unless the scene clearly shows family, close "
                "friends, children or animals being addressed.")
    if forms:
        return (f"Formality: prefer the informal address ({forms[1]}) unless the scene clearly shows strangers, "
                "superiors or a formal setting.")
    if code in {"ja", "ko"}:
        return ("Formality: use polite forms more often than the default." if level == "more"
                else "Formality: use plain, casual forms more often than the default, except toward superiors.")
    return ("Formality: where the language allows it, use a more polite, formal register; never change meaning."
            if level == "more" else
            "Formality: where the language allows it, use a more relaxed, casual register; never change meaning.")


TARGET_PROFILES = {
    UNIVERSAL_PROFILE.name: UNIVERSAL_PROFILE,
    ARABIC_MEDIA_PROFILE.name: ARABIC_MEDIA_PROFILE,
}

LLM_PROFILE_PROVIDERS = {
    "agent_assisted",
    "openrouter",
    "openai",
    "custom_openai",
    "gemini",
    "ollama",
}
ARABIC_GENDER_MODES = {"off", "targeted", "strict"}


def with_character_name_rule(profile: TargetProfile, mode: str) -> TargetProfile:
    delimiters = {
        "model-quotes": 'straight double quotes ("…", ASCII U+0022 on both sides, not «…» or “…” even if customary)',
        "model-parentheses": "parentheses (…), one opening ( before the name and one closing ) after it",
    }
    if mode not in delimiters:
        return profile
    # The model writes the final punctuation itself (owner decision 2026-12-11): no private markers that
    # Nyx would have to decode, because a model can garble an invented marker and it then leaks to the TV.
    language = profile.language or next(iter(profile.target_languages), "")
    parts = language.split("-")
    marks = {
        "ar": "«…»", "fa": "«…»", "ur": "«…»", "he": '"…"',
        "zh": "“…”", "ja": "「…」", "ko": "“…”",
    }.get(parts[0])
    if "latn" in parts:
        marks = None
    elif parts[0] == "zh" and "hant" in parts:
        marks = "「…」"
    example = " as in (Alex Rivera)" if mode == "model-parentheses" else ""
    rule = (
        f"Recognize names from the dialogue and put each explicit personal name or nickname in "
        f"{delimiters[mode]}, keeping the full name together{example} and titles and punctuation outside. "
    )
    if marks:
        rule += (f"Use {marks} around complete proper names of places, groups, organizations and departments "
                 "only, excluding generic descriptions. ")
    else:
        rule += "Use normal capitalization without added quotes for places and organizations. "
    rule += (
        "Preserve dialogue quotes and sound cues, never double-wrap or add names from speaker labels, "
        "and leave uncertain names, pronouns and ordinary words unwrapped."
    )
    return replace(profile, prompt_rules=(*profile.prompt_rules, rule))


def with_arabic_gender_mode(profile: TargetProfile, mode: str | None) -> TargetProfile:
    normalized = str(mode or "off").strip().casefold()
    if normalized not in ARABIC_GENDER_MODES:
        raise ValueError(f"Unsupported Arabic gender mode: {mode}")
    if profile.name != "arabic-media":
        normalized = "off"
    return replace(profile, arabic_gender_mode=normalized)


def resolve_target_profile(requested: str | None, target_language: str) -> TargetProfile:
    normalized_target = normalize_language(target_language).casefold()
    name = (requested or "auto").strip().casefold()
    if normalized_target.startswith("ar-latn") and name in {"auto", "arabic-media"}:
        return replace(ARABIC_MEDIA_PROFILE, language=normalized_target, prompt_rules=(
            "Use Modern Standard Arabic in Latin script unless the context requests dialect.",
            "Write names consistently and preserve pronoun agreement.",
            ARABIC_MEDIA_PROFILE.prompt_rules[2],
        ))
    if name == "auto":
        if normalized_target == "ar" or normalized_target.startswith("ar-"):
            return ARABIC_MEDIA_PROFILE
        return LANGUAGE_PROFILES.get(normalized_target.split("-", 1)[0],
                                     replace(UNIVERSAL_PROFILE, language=normalized_target))
    try:
        profile = replace(TARGET_PROFILES[name], language=normalized_target)
    except KeyError as exc:
        raise ValueError(f"Unsupported target profile: {requested}") from exc
    if profile.target_languages and not any(
        normalized_target == language or normalized_target.startswith(language + "-")
        for language in profile.target_languages
    ):
        raise ValueError(
            f"Target profile '{profile.name}' is not compatible with target language '{target_language}'"
        )
    return profile


def profile_generation_enforced(provider: str) -> bool:
    from nyx_ai_translator.providers.routing import normalize_provider_alias

    return normalize_provider_alias(provider) in LLM_PROFILE_PROVIDERS
