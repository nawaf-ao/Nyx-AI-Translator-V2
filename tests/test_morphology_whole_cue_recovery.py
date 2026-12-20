import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderUsage


def document(styled=False):
    style = r"{\b1}" if styled else ""
    return core.parse_subtitle_text(
        "[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,Put{style}\\Nus in front!\n"
        "Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,Wait!\n", ".ass")


def test_recovery_translates_one_whole_cue_and_leaves_other_cues(monkeypatch):
    doc = document()
    cfg = core.default_config()
    first, second = doc.units
    mapping = {first.id: "ضع<ASS_BREAK_1>نا في المقدمة!", second.id: "انتظر!"}
    seen = []
    def translate(units, *_args, **kwargs):
        seen.append(units[0].text)
        assert units[0].id == first.id
        return {first.id: "ضعنا في المقدمة!"}
    monkeypatch.setattr(core, "translate_chunk", translate)
    usage = ProviderUsage()
    fixed = core.recover_break_only_morphology(doc, mapping, "en", "ar", "openrouter", cfg, usage=usage)
    assert seen == ["Put us in front!"]
    assert fixed[first.id].replace("<ASS_BREAK_1>", " ") == "ضعنا في المقدمة!"
    assert fixed[second.id] == mapping[second.id]
    assert mapping[first.id] == "ضع<ASS_BREAK_1>نا في المقدمة!"
    assert usage.protected_segment_fallback_count == 1
    assert core.arabic_bound_morphology_issue_ids(doc, core.rebuild_subtitle_for_target(doc, fixed, "ar")) == ()


@pytest.mark.parametrize("failure", [ValueError("bad response"), core.ProviderError("network", "offline")])
def test_failed_recovery_preserves_prior_mapping(monkeypatch, failure):
    doc = document()
    first, second = doc.units
    mapping = {first.id: "ضع<ASS_BREAK_1>نا في المقدمة!", second.id: "انتظر!"}
    def fail(*_args, **_kwargs):
        raise failure
    monkeypatch.setattr(core, "translate_chunk", fail)
    assert core.recover_break_only_morphology(doc, mapping, "en", "ar", "openrouter", core.default_config()) == mapping


def test_style_complex_cue_never_enters_independent_fragment_fallback(monkeypatch):
    doc = document(styled=True)
    first, second = doc.units
    mapping = {first.id: "<TAG_1>ضع<ASS_BREAK_2>نا في المقدمة!", second.id: "انتظر!"}
    monkeypatch.setattr(core, "arabic_bound_morphology_issue_ids", lambda *a: (first.id,))
    def forbidden(*args, **kwargs):
        raise AssertionError("Style-complex cues cannot enter fragment fallback")
    monkeypatch.setattr(core, "translate_single_unit_segments", forbidden)
    assert core.recover_break_only_morphology(doc, mapping, "en", "ar", "openrouter", core.default_config()) == mapping


def test_normal_file_pipeline_uses_bounded_recovery_after_strict_retry(tmp_path, monkeypatch):
    path = tmp_path / "source.ass"
    doc = document()
    path.write_text("\n".join(doc.original_lines) + "\n", encoding="utf-8")
    first, second = doc.units
    initial_calls = []
    whole_calls = []
    def normal(units, *_args, **_kwargs):
        initial_calls.append([u.id for u in units])
        return {u.id: "ضع<ASS_BREAK_1>نا في المقدمة!" if u.id == first.id else "انتظر!" for u in units}
    def whole(units, *_args, **_kwargs):
        whole_calls.append(units[0].text)
        return {first.id: "ضعنا في المقدمة!"}
    monkeypatch.setattr(core, "translate_units", normal)
    monkeypatch.setattr(core, "translate_chunk", whole)
    monkeypatch.setattr(core, "selective_review_candidates", lambda *_a, **_kw: [])
    cfg = core.default_config()
    cfg["general"].update(default_quality="balanced", add_translator_note=False)
    output = core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg)
    assert len(initial_calls) == 2
    assert whole_calls == ["Put us in front!"]
    rebuilt = core.parse_subtitle_text(output.read_text(encoding="utf-8-sig"), ".ass")
    assert len(rebuilt.units) == 2
    assert "ضعنا" in rebuilt.units[0].original_text
    assert core.arabic_bound_morphology_issue_ids(doc, output.read_text(encoding="utf-8-sig")) == ()
