"""Fragment fallback must not merge words around preserved ASS controls."""
import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.scheduler import translate_single_unit_segments


@pytest.mark.parametrize(('source', 'translated', 'expected'), [
    ('<TAG_1>that<TAG_2> title', ['ذلك', 'العنوان'], '<TAG_1>ذلك<TAG_2> العنوان'),
    ('this <TAG_1>title<TAG_2>', ['هذا', 'العنوان'], 'هذا <TAG_1>العنوان<TAG_2>'),
    ('this <TAG_1>fine<TAG_2> title', ['هذا', 'الجميل', 'العنوان'], 'هذا <TAG_1>الجميل<TAG_2> العنوان'),
    ('<TAG_1>un<TAG_2>broken', ['un', 'broken'], '<TAG_1>un<TAG_2>broken'),
    ('<TAG_1>pre<TAG_2>fix', ['ب', 'الكلمة'], '<TAG_1>ب<TAG_2>الكلمة'),
    ('a  <TAG_1>b<TAG_2>\tc', ['a ', 'b', ' c'], 'a  <TAG_1>b<TAG_2>\tc'),
    ('a<TAG_1> b <TAG_2>c', ['a', ' b ', 'c'], 'a<TAG_1> b <TAG_2>c'),
])
def test_fragment_boundary_whitespace(source, translated, expected):
    # Typeset signs remain on the protected path; dialogue now gets one whole-cue reply.
    unit = TranslationUnit('4', source, source, tags={'__style__': 'Sign', '<TAG_1>': r'{\i1}', '<TAG_2>': r'{\i0}'})
    responses = iter(translated)
    def translate(units, *args, **kwargs):
        return {units[0].id: next(responses)}
    # Language-neutral assembly: Arabic refinement must not mask the spacing
    # behavior under test, including intentionally adjacent styled fragments.
    result = translate_single_unit_segments(unit, 'en', 'fr', 'openrouter',
        {'general': {'rtl_inline_style_cleanup': 'off'}}, translate_chunk_func=translate)
    assert result['4'] == expected
    assert unit.text == source


def test_arabic_styled_title_break_retains_word_separator():
    source = 'Not really living up to <ASS_BREAK_3><TAG_1>that<TAG_2> title, now, are you?'
    unit = TranslationUnit('4', source, source, tags={
        '<ASS_BREAK_3>': r'\N', '<TAG_1>': r'{\i1}', '<TAG_2>': r'{\i0}'})
    whole = 'أنت لا ترقى إلى مستوى ذلك اللقب، أليس كذلك؟'
    calls = []
    def translate(units, *args, **kwargs):
        calls.append(units[0].text)
        return {units[0].id: whole}
    result = translate_single_unit_segments(unit, 'en', 'ar', 'openrouter',
        {'general': {'rtl_inline_style_cleanup': 'off'}}, translate_chunk_func=translate)['4']
    assert calls == ['Not really living up to that title, now, are you?']
    assert result.count('<ASS_BREAK_3>') == 1
    assert result.replace('<ASS_BREAK_3>', ' ') == whole
    assert unit.text == source
