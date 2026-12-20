"""OCR source-language selection independent from translation languages."""

from __future__ import annotations

from dataclasses import dataclass


class OcrLanguageError(ValueError):
    """Raised when an OCR language cannot be resolved to an installed model."""


@dataclass(frozen=True)
class OcrLanguage:
    code: str
    tesseract_code: str
    display_name: str

    @property
    def model_filename(self) -> str:
        return f"{self.tesseract_code}.traineddata"


_LANGUAGES = (
    OcrLanguage("ar", "ara", "Arabic"),
    OcrLanguage("de", "deu", "German"),
    OcrLanguage("en", "eng", "English"),
    OcrLanguage("es", "spa", "Spanish"),
    OcrLanguage("fr", "fra", "French"),
    OcrLanguage("it", "ita", "Italian"),
    OcrLanguage("ja", "jpn", "Japanese"),
    OcrLanguage("ko", "kor", "Korean"),
    OcrLanguage("pt", "por", "Portuguese"),
    OcrLanguage("ru", "rus", "Russian"),
    OcrLanguage("tr", "tur", "Turkish"),
    OcrLanguage("zh-Hans", "chi_sim", "Chinese (Simplified)"),
    OcrLanguage("zh-Hant", "chi_tra", "Chinese (Traditional)"),
)

_ALIASES: dict[str, OcrLanguage] = {}
for _language in _LANGUAGES:
    for _alias in (
        _language.code,
        _language.tesseract_code,
        _language.display_name,
        _language.display_name.replace(" ", "-"),
    ):
        _ALIASES[_alias.casefold()] = _language

_ALIASES.update({
    "eng-us": _ALIASES["en"],
    "eng-gb": _ALIASES["en"],
    "en-us": _ALIASES["en"],
    "en-gb": _ALIASES["en"],
    "ger": _ALIASES["de"],
    "fre": _ALIASES["fr"],
    "japanese": _ALIASES["ja"],
    "chi-sim": _ALIASES["zh-hans"],
    "chi-tra": _ALIASES["zh-hant"],
    "zh-cn": _ALIASES["zh-hans"],
    "zh-sg": _ALIASES["zh-hans"],
    "zh-tw": _ALIASES["zh-hant"],
    "zh-hk": _ALIASES["zh-hant"],
})


def supported_ocr_languages() -> tuple[OcrLanguage, ...]:
    return _LANGUAGES


def resolve_ocr_language(value: str | None, track_language: str | None = None) -> OcrLanguage:
    """Resolve a user choice, falling back to track metadata only for auto.

    Track metadata is treated as a hint. Callers should still show the resolved
    language to the user before downloading a model or starting a long OCR run.
    """

    selected = (value or "auto").strip()
    if selected.casefold() in {"", "auto", "detect", "detected"}:
        selected = (track_language or "").strip()
        if not selected or selected.casefold() in {"und", "unknown", "auto"}:
            raise OcrLanguageError(
                "OCR language is unknown; select the language visible in the image subtitle "
                "with --ocr-language (for example: --ocr-language English)."
            )
    language = _ALIASES.get(selected.casefold())
    if language is None:
        choices = ", ".join(item.display_name for item in _LANGUAGES)
        raise OcrLanguageError(f"Unsupported OCR language {selected!r}. Supported languages: {choices}")
    return language


def metadata_language(value: str | None) -> str | None:
    """Preview only metadata that Auto can actually resolve."""
    try:
        return resolve_ocr_language("auto", value).display_name
    except OcrLanguageError:
        return None
