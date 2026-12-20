from nyx_ai_translator import core
from nyx_ai_translator.pipeline.quality import selective_review_candidates


def test_removed_emphasis_does_not_trigger_review_but_required_break_does():
    doc = core.parse_subtitle_text('1\n00:00:01,000 --> 00:00:02,000\n<i>Hello.</i>\n', '.srt')
    assert selective_review_candidates(doc, {'1': 'مرحبا.'}, source_language='en',
        target_language='ar', rtl_inline_style_cleanup='emphasis') == []
    assert selective_review_candidates(doc, {'1': 'مرحبا.'}, source_language='en',
        target_language='ar', rtl_inline_style_cleanup='off')
    doc = core.parse_subtitle_text('1\n00:00:01,000 --> 00:00:02,000\n<i>Hello.\nGoodbye.</i>\n', '.srt')
    assert selective_review_candidates(doc, {'1': 'مرحبا. وداعا.'}, source_language='en',
        target_language='ar', rtl_inline_style_cleanup='emphasis')


def test_reviewed_wording_is_accepted_when_emphasis_was_intentionally_removed(tmp_path, monkeypatch):
    source = tmp_path / 'source.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:02,000\n<i>I will not hold back.</i>\n', encoding='utf-8')
    calls = []
    def translate(units, *_args, **_kwargs):
        calls.append(units)
        return {'1': 'لن أحتفظ بشيء.' if len(calls) == 1 else 'لن أكبح قوتي.'}
    monkeypatch.setattr(core, 'translate_units', translate)
    monkeypatch.setattr(core, 'selective_review_candidates', lambda doc, *_args, **_kwargs: [doc.units[0]])
    cfg = core.default_config()
    cfg['general'].update(default_quality='refined',rtl_inline_style_cleanup='emphasis',add_translator_note=False)
    trace = {}
    out = core.translate_subtitle_file(source, 'en', 'ar', 'openrouter', cfg, trace=trace)
    assert 'لن أكبح قوتي.' in out.read_text(encoding='utf-8-sig')
    assert len(calls) == 2
    assert trace['selective_review']['strict_retry_ids'] == []
