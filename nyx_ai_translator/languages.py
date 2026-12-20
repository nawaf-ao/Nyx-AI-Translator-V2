"""Shared language-code normalization."""

from __future__ import annotations

import re


LANG_CODE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")

LANGUAGE_ALIASES = {
    "arabic": "ar", "english": "en", "japanese": "ja", "korean": "ko",
    "french": "fr", "spanish": "es", "german": "de", "italian": "it",
    "portuguese": "pt", "turkish": "tr", "chinese": "zh", "russian": "ru",
    "dutch": "nl", "polish": "pl", "hindi": "hi", "persian": "fa", "farsi": "fa",
    "hebrew": "he", "ukrainian": "uk", "greek": "el", "thai": "th",
    "vietnamese": "vi", "indonesian": "id", "swedish": "sv", "norwegian": "no",
    "danish": "da", "finnish": "fi", "czech": "cs", "romanian": "ro",
    "ara": "ar", "eng": "en", "jpn": "ja", "kor": "ko",
    "fra": "fr", "fre": "fr", "spa": "es", "deu": "de", "ger": "de",
    "ita": "it", "por": "pt", "tur": "tr", "zho": "zh", "chi": "zh", "rus": "ru",
    "nld": "nl", "dut": "nl", "pol": "pl", "hin": "hi", "fas": "fa", "per": "fa",
    "heb": "he", "ukr": "uk", "ell": "el", "gre": "el", "tha": "th", "vie": "vi",
    "ind": "id", "swe": "sv", "nor": "no", "dan": "da", "fin": "fi", "ces": "cs",
    "cze": "cs", "ron": "ro", "rum": "ro",
    "auto": "auto", "automatic": "auto", "detect": "auto", "und": "auto", "unknown": "auto",
}


def normalize_language(value: str | None) -> str:
    if not value:
        return "auto"
    value = value.strip().replace("_", "-")
    aliased = LANGUAGE_ALIASES.get(value.lower(), value)
    if aliased.lower() == "auto":
        return "auto"
    parts = aliased.split("-")
    if not parts or not re.fullmatch(r"[A-Za-z]{2,3}", parts[0]):
        return aliased
    normalized = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            normalized.append(part.title())
        elif len(part) == 2 and part.isalpha():
            normalized.append(part.upper())
        else:
            normalized.append(part)
    return "-".join(normalized)


def script_language(value: str | None) -> str:
    """QA key only. A declared non-Arabic script overrides Arabic-script defaults."""
    tag = normalize_language(value)
    base, _, rest = tag.partition("-")
    script = rest.partition("-")[0]
    if base == "ar" and len(script) == 4 and script.isalpha() and script != "Arab":
        return tag
    return base.casefold()


def target_is_arabic(target_language: str) -> bool:
    """Whether Arabic-script rules apply, independent of the language profile."""
    return script_language(target_language) == "ar"


# Display only. Keep routing, filenames and structured language fields on the original codes.
_PROMPT_NAMES: dict[str, str] = {}
for _alias, _code in LANGUAGE_ALIASES.items():
    if len(_alias) > 3 and _code != "auto":
        _PROMPT_NAMES.setdefault(_code, _alias.title())
_PROMPT_NAMES.update({
    "pt-BR": "Brazilian Portuguese", "pt-PT": "European Portuguese",
    "zh-Hans": "Simplified Chinese", "zh-Hant": "Traditional Chinese",
    "en-US": "American English", "en-GB": "British English",
    "ms": "Malay", "bn": "Bengali", "ur": "Urdu", "ta": "Tamil", "fil": "Filipino",
    "ca": "Catalan", "hu": "Hungarian", "sk": "Slovak", "sr": "Serbian",
    "bg": "Bulgarian", "hr": "Croatian", "sw": "Swahili", "sl": "Slovenian",
})


def prompt_language(value: str) -> str:
    """Display a known name alongside its precise tag, retaining unknown tags."""
    code = normalize_language(value)
    name = _PROMPT_NAMES.get(code) or _PROMPT_NAMES.get(code.split("-", 1)[0])
    return f"{name} ({code})" if name else code
