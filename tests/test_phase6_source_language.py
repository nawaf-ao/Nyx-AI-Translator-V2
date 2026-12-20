import json
from pathlib import Path

import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.pipeline.source_language import (
    representative_units,
    resolve_source_language,
)


FIXTURES = Path(__file__).parent / "fixtures" / "phase6"


def fixture_units(filename: str):
    text = (FIXTURES / filename).read_text(encoding="utf-8")
    return nyx.parse_subtitle_text(text, ".srt").units


def test_explicit_source_is_authoritative_without_detector_call():
    class ForbiddenDetector:
        def detect_multiple_languages_of(self, _text):
            raise AssertionError("explicit source must not invoke detector")

    result = resolve_source_language("French", fixture_units("english.srt"), detector=ForbiddenDetector())

    assert result.resolved == "fr"
    assert result.provider_source == "fr"
    assert result.method == "user"
    assert result.confidence == 1.0


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("english.srt", "en"), ("french.srt", "fr"), ("arabic.srt", "ar"), ("japanese.srt", "ja")],
)
def test_offline_detector_resolves_monolingual_phase6_fixtures(filename, expected):
    result = resolve_source_language("auto", fixture_units(filename))

    assert result.resolved == expected
    assert result.provider_source == expected
    assert result.method == "content"
    # Compact Lingua mode avoids loading the multi-gigabyte high-accuracy
    # detector; the language must still lock correctly with strong evidence.
    assert result.confidence >= 0.80
    assert not result.mixed
    assert len(result.sampled_unit_ids) == 12


def test_offline_detector_preserves_auto_for_material_mixed_language_input():
    result = resolve_source_language("auto", fixture_units("mixed.srt"))

    assert result.mixed
    assert result.provider_source == "auto"
    assert result.method == "content-mixed"
    assert {candidate.code for candidate in result.candidates} >= {"en", "fr", "ar", "ja"}


def test_content_corroborates_three_letter_embedded_metadata():
    result = resolve_source_language("auto", fixture_units("english.srt"), metadata_language="eng")

    assert result.resolved == "en"
    assert result.metadata_language == "en"
    assert result.method == "metadata+content"
    assert not result.warnings


def test_strong_content_conflict_overrides_metadata_with_warning():
    result = resolve_source_language("auto", fixture_units("english.srt"), metadata_language="fra")

    assert result.resolved == "en"
    assert result.method == "content-overrode-metadata"
    assert result.warnings and "metadata suggests fr" in result.warnings[0]


def test_metadata_is_used_when_text_is_too_weak_to_detect():
    units = [nyx.TranslationUnit(id="1", text="!", original_text="!")]

    result = resolve_source_language("auto", units, metadata_language="jpn")

    assert result.resolved == "ja"
    assert result.method == "metadata"
    assert result.confidence == 0.6


def test_representative_sampling_covers_beginning_middle_and_end():
    units = [nyx.TranslationUnit(id=str(i), text=f"This is usable sentence number {i}.", original_text="") for i in range(100)]

    sampled = representative_units(units, max_units=5)

    assert [unit.id for unit in sampled] == ["0", "25", "50", "74", "99"]


def test_subtitle_pipeline_locks_auto_source_and_reports_resolution(tmp_path, monkeypatch):
    source = tmp_path / "sample.srt"
    source.write_text((FIXTURES / "english.srt").read_text(encoding="utf-8"), encoding="utf-8")
    seen = {}

    def fake_translate(units, source_language, target_language, *args, **kwargs):
        seen["source"] = source_language
        return {unit.id: "ترجمة" for unit in units}

    monkeypatch.setattr(nyx, "translate_units", fake_translate)
    trace = {}
    output = nyx.translate_subtitle_file(
        source, "auto", "ar", "free", nyx.default_config(), overwrite=True, trace=trace,
    )

    assert output.exists()
    assert seen["source"] == "en"
    assert trace["language_resolution"]["requested"] == "auto"
    assert trace["language_resolution"]["resolved"] == "en"
    assert trace["language_resolution"]["provider_source"] == "en"


def test_checkpoint_records_locked_source_resolution(tmp_path, monkeypatch):
    source = tmp_path / "sample.srt"
    source.write_text((FIXTURES / "french.srt").read_text(encoding="utf-8"), encoding="utf-8")
    checkpoint_dir = tmp_path / "state"
    monkeypatch.setattr(
        nyx,
        "translate_units",
        lambda units, *args, **kwargs: {unit.id: "Übersetzung" for unit in units},
    )

    nyx.translate_subtitle_file(
        source, "auto", "de", "free", nyx.default_config(), overwrite=True,
        resume=True, checkpoint_dir=checkpoint_dir,
    )
    state_path = nyx.checkpoint_path_for(source, checkpoint_dir, "de")
    state = json.loads(state_path.read_text(encoding="utf-8"))

    assert state["schema_version"] == 3
    assert state["source_language"] == "fr"
    assert state["source_resolution"]["requested"] == "auto"
    assert state["source_resolution"]["resolved"] == "fr"


@pytest.mark.parametrize("name", ["movie.hi.srt", "movie.sdh.srt", "movie.cc.srt"])
def test_accessibility_suffixes_do_not_lock_source_language(name):
    assert nyx.source_language_from_filename(Path(name)) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [("movie.en.srt", "en"), ("movie.hin.srt", "hi"), ("movie.Hindi.srt", "hi")],
)
def test_unambiguous_filename_languages_still_lock(name, expected):
    assert nyx.source_language_from_filename(Path(name)) == expected
