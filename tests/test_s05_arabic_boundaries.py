import re
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ValidationResult
from nyx_ai_translator.pipeline.qa import (
    refine_arabic_media_translation,
    repair_arabic_line_break_prefixes,
    semantic_media_quality_issues,
    unit_review_severity,
)


@pytest.mark.parametrize(('target','draft','invalid'),[
    ('ar','لا تدع أحدًا ي逃逃!',['逃']),
    ('he','אל ת逃!', ['逃']),
    ('ja','逃げろ!', []),
    ('ar','مرحبًا IBM José.', []),
])
def test_script_repair_retranslates_source_without_poisoned_draft(target,draft,invalid):
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.providers.protocol import translation_prompt
    unit=TranslationUnit('1','Do not let them escape!','',tags={
        '__review_script_leakage__':'1','__review_translation__':draft})
    messages=translation_prompt([unit],'en',target)
    item=json.loads(messages[-1]['content'].split('Translate all subtitle text:\n',1)[1])[0]
    assert 'invalid_target_characters' not in item
    assert 'rejected_translation' not in item
    assert 'draft_translation' not in item
    assert 'preserving a good draft' not in messages[0]['content']
    assert 'afresh' in messages[0]['content']
    assert item['text']==unit.text
    normal=translation_prompt([TranslationUnit('1','Hello.','')],'en',target)
    assert 'invalid_target_characters' not in str(normal)


def test_hard_script_repair_retains_facts_and_matching_terms_without_mutating_context():
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.context import ContextState
    from nyx_ai_translator.providers.protocol import translation_prompt
    unit=TranslationUnit('2','Commander waits<ASS_BREAK_1>here.','',tags={
        '__review_script_leakage__':'1','__review_translation__':'ينتظر逃',
        '<ASS_BREAK_1>':r'\N'})
    context=ContextState(user_context='The commander is a woman.',show_name='Test show',
        glossary={'Commander':'القائدة','Unrelated':'غير ذي صلة'},translation_style='anime',
        mode='full',previous_pairs=[(['other'],['POISON'])],
        document_units=[TranslationUnit('1','Unrelated nearby cue.',''),unit])
    messages=translation_prompt([unit],'en','ar',context_state=context)
    text=messages[-1]['content']
    assert 'The commander is a woman.' in text
    assert 'Commander = القائدة' in text
    assert 'Unrelated' not in text and 'POISON' not in text and 'ينتظر逃' not in text
    assert 'Requested translation style: anime' in text
    assert '<ASS_BREAK_1>' in text
    assert context.mode=='full' and context.translation_style=='anime'
    assert 'Unrelated' in context.glossary and context.previous_pairs


@pytest.mark.parametrize('br', ['<ASS_BREAK_1>', r'\N', r'\n', '\n'])
@pytest.mark.parametrize(('before','after'), [
    ('اذهب إلى كوامين و{br}انتظر الجيش.', 'اذهب إلى كوامين و{br}انتظر الجيش.'),
    ('فرق تعمل ك{br}تعزيزات.', 'فرق تعمل ك{br}تعزيزات.'),
    ('راقب أمهاتك و{br}أجدادك.', 'راقب أمهاتك و{br}أجدادك.'),
    ('انتظر{br}و اذهب.', 'انتظر{br}و اذهب.'),
    ('رحمة حتى لـ{br}حلفائه.', 'رحمة حتى{br}لحلفائه.'),
    ('تعمل كـ{br}تعزيزات.', 'تعمل{br}كتعزيزات.'),
    ('مع الـ{br}حلفاء.', 'مع{br}الحلفاء.'),
    ('كانوا على اليسار، و{br}استدعاهم الزعيم.', 'كانوا على اليسار، و{br}استدعاهم الزعيم.'),
    ('انتظروا. و{br}استمعوا.', 'انتظروا. و{br}استمعوا.'),
    ('انتظروا! و{br}استمعوا.', 'انتظروا! و{br}استمعوا.'),
])
def test_repair_prefix_without_changing_breaks(br,before,after):
    raw = before.format(br=br)
    fixed = repair_arabic_line_break_prefixes(raw)
    assert fixed == after.format(br=br)
    assert repair_arabic_line_break_prefixes(fixed) == fixed
    assert not semantic_media_quality_issues('', fixed, domain_pack='none')
    assert re.findall(r'<ASS_BREAK_\d+>|\\[Nn]|\n',fixed) == re.findall(r'<ASS_BREAK_\d+>|\\[Nn]|\n',raw)


@pytest.mark.parametrize('text', [
    'الحرف "و"<ASS_BREAK_1>هو حرف عطف.',
    'اذهب و<ASS_BREAK_1><TAG_2>انتظر.',
    'اذهب و<ASS_BREAK_1>John.',
    'اذهب و<ASS_BREAK_1>3.',
    'استدرج<ASS_BREAK_1>ني.',
    'و<ASS_BREAK_1>انتظر.',  # Do not empty the preceding line.
    'الحرف "و"، و<ASS_BREAK_1>انتظر.',  # Do not attach through quoted letters.
    'IBM، و<ASS_BREAK_1>انتظر.',
])
def test_repair_does_not_guess_or_cross_protected_spans(text):
    assert repair_arabic_line_break_prefixes(text) == text


def test_common_pipeline_applies_repair_only_for_arabic():
    raw='اذهب وـ<ASS_BREAK_1>انتظر.'
    assert refine_arabic_media_translation('',raw,'ar','none') == 'اذهب<ASS_BREAK_1>وانتظر.'
    assert refine_arabic_media_translation('',raw,'fr','none') == raw


def test_review_distinguishes_a_bare_letter_from_a_split_word():
    # A break introduced in the translation survives source-marker removal.
    doc = core.parse_subtitle_text('1\n00:00:01,000 --> 00:00:03,000\nGo and wait.\n', '.srt')

    def review(text):
        return unit_review_severity(doc.units[0], text, ValidationResult(True), 'ar', source_language='en')

    assert review(r'اذهب و\Nانتظر.') == ('ok', '')
    severity, detail = review(r'ساعد\Nني الآن.')
    assert severity == 'warning'
    assert 'bound suffix' in detail


def test_review_retains_project_facts_but_not_generated_gender_context():
    from nyx_ai_translator.pipeline.context import ContextState
    original = ContextState(user_context='A named woman commands this army.',
        glossary={'Commander':'القائدة'}, previous_pairs=[(['you'],['أنتِ'])],
        scene_summaries=['unverified'], terminology_decisions={'bad':'proposal'})
    review=original.source_review_copy()
    assert review.user_context == original.user_context
    assert review.glossary == original.glossary
    assert review.glossary is not original.glossary
    assert not review.previous_pairs and not review.scene_summaries and not review.terminology_decisions
    assert review.mode == 'nearby'


def test_missing_approved_name_enters_review_with_targeted_hint():
    from nyx_ai_translator.pipeline.quality import selective_review_candidates
    from nyx_ai_translator.providers.protocol import translation_prompt
    doc=core.parse_subtitle_text('1\n00:00:01,000 --> 00:00:03,000\nHuan Yi!\n','.srt')
    glossary={'Huan Yi':'كانكي', 'Yi':'يي'}
    selected=selective_review_candidates(doc,{'1':'هوان يي!'},source_language='en',target_language='ar',glossary=glossary)
    assert len(selected) == 1
    assert 'كانكي' in selected[0].tags['__review_glossary__']
    messages=translation_prompt(selected,'en','ar')
    assert 'approved_terminology_to_check' in messages[1]['content']
    assert 'Selective review pass' in messages[0]['content']
    assert not selective_review_candidates(doc,{'1':'كانكي!'},source_language='en',target_language='ar',glossary={'Huan Yi':'كانكي'})


def test_break_only_fallback_translates_whole_idiom_and_preserves_markers():
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.scheduler import translate_single_unit_segments
    unit=TranslationUnit('7','Live<ASS_BREAK_1>up to expectations.','',tags={'<ASS_BREAK_1>':r'\N'})
    requests=[]
    def translate(units,*args,**kwargs):
        requests.append(units[0].text)
        assert '<ASS_BREAK_1>' not in units[0].tags
        return {'7':'كن على قدر التوقعات.'}
    result=translate_single_unit_segments(unit,'en','ar','openrouter',{'general':{}},translate_chunk_func=translate)
    assert requests == ['Live up to expectations.']
    assert result['7'].replace('<ASS_BREAK_1>',' ') == 'كن على قدر التوقعات.'
    assert result['7'].count('<ASS_BREAK_1>') == 1


def test_whole_cue_fallback_does_not_make_empty_lines():
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.scheduler import translate_single_unit_segments
    unit=TranslationUnit('7','Go<ASS_BREAK_1>on.','')
    with pytest.raises(ValueError,match='nonempty lines'):
        translate_single_unit_segments(unit,'en','ar','openrouter',{'general':{}},
            translate_chunk_func=lambda *a,**k:{'7':'استمر.'})


def test_approved_memory_is_not_overwritten_by_optional_review(tmp_path,monkeypatch):
    from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint
    source=tmp_path/'source.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:03,000\nHello.\n',encoding='utf-8')
    doc=core.parse_subtitle_text(source.read_text(encoding='utf-8'),'.srt')
    path=tmp_path/'memory.sqlite3'
    with TranslationMemory(path) as memory:
        entry=memory.propose(doc.units[0].text,'مرحبًا.','en','ar',context_fingerprint(doc.units,0))
        memory.set_status(entry,'approved')
    cfg=core.default_config()
    cfg['general'].update(default_quality='refined',translation_memory=str(path),add_translator_note=False)
    monkeypatch.setattr(core,'selective_review_candidates',lambda doc,*a,**kw:doc.units)
    def forbidden(*a,**kw):
        raise AssertionError('Approved memory must not be silently rewritten by a model')
    monkeypatch.setattr(core,'translate_units',forbidden)
    trace={}
    output=core.translate_subtitle_file(source,'en','ar','openrouter',cfg,trace=trace)
    assert 'مرحبًا.' in output.read_text(encoding='utf-8-sig')
    assert trace['translation_memory']['hits']==1
    assert not trace['selective_review']['cue_ids']


@pytest.mark.parametrize('text',['أنا مǎ تشينغ.','كل الفضل لمǎ تشينغ.','مa\u030c تشينغ','مَǎ تشينغ'])
def test_unicode_latin_spliced_into_arabic_is_not_accepted(text):
    from nyx_ai_translator.pipeline.qa import _has_unexpected_script,SCRIPT_SPECS
    assert _has_unexpected_script(text,'ar',SCRIPT_SPECS['ar'][1])


def test_separated_latin_proper_name_with_arabic_punctuation_remains_allowed():
    from nyx_ai_translator.pipeline.qa import _has_unexpected_script,SCRIPT_SPECS
    assert not _has_unexpected_script('مرحبًا José، أهلًا.','ar',SCRIPT_SPECS['ar'][1])


def test_final_script_repair_carries_draft_and_relevant_approved_terms(tmp_path,monkeypatch):
    import json
    from nyx_ai_translator.pipeline.context import ContextState
    source=tmp_path/'source.srt'
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nMǎ Cheng is here.\n",encoding='utf-8')
    context=ContextState(glossary={'Mǎ Cheng':'باتي','Unrelated':'آخر'},mode='nearby')
    calls=[]
    def translate(units,*args,**kwargs):
        calls.append(units)
        if len(calls)==1:
            return {'1':'مǎ تشينغ هنا.'}
        assert units[0].tags['__review_translation__']=='مǎ تشينغ هنا.'
        assert json.loads(units[0].tags['__review_glossary__'])=={'Mǎ Cheng':'باتي'}
        return {'1':'باتي هنا.'}
    monkeypatch.setattr(core,'translate_units',translate)
    cfg=core.default_config()
    cfg['general'].update(default_quality='balanced',qa_mode='pro',add_translator_note=False)
    cfg['_runtime']={'explicit_quality_controls':['qa_mode']}
    result=core.translate_subtitle_file(source,'en','ar','openrouter',cfg,context_state=context)
    assert len(calls)==2
    assert 'باتي هنا.' in result.read_text(encoding='utf-8-sig')


@pytest.mark.parametrize('target',['ar','he','ru','ja'])
@pytest.mark.parametrize('text',['I am Mǎ Cheng.','We are Qin.','You can go!','She is here.'])
def test_short_english_clause_is_not_exempt_as_a_proper_name(target,text):
    from nyx_ai_translator.pipeline.qa import _has_unexpected_script,SCRIPT_SPECS
    assert _has_unexpected_script(text,target,SCRIPT_SPECS[target][1])


@pytest.mark.parametrize('text',['Mǎ Cheng','IBM','John Smith','AM','I Amsterdam'])
def test_short_clause_check_does_not_flag_standalone_names_and_codes(text):
    from nyx_ai_translator.pipeline.qa import _has_unexpected_script,SCRIPT_SPECS
    assert not _has_unexpected_script(text,'ar',SCRIPT_SPECS['ar'][1])


def test_final_repair_cannot_turn_hybrid_into_untranslated_sentence_and_pass(tmp_path,monkeypatch):
    source=tmp_path/'source.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:03,000\nI am Mǎ Cheng.\n',encoding='utf-8')
    calls=[]
    def translate(*args,**kwargs):
        calls.append(1)
        return {'1':'أنا مǎ تشينغ.' if len(calls)==1 else 'I am Mǎ Cheng.'}
    monkeypatch.setattr(core,'translate_units',translate)
    cfg=core.default_config()
    cfg['general'].update(default_quality='balanced',qa_mode='pro',add_translator_note=False)
    cfg['_runtime']={'explicit_quality_controls':['qa_mode']}
    with pytest.raises(RuntimeError,match='target-language script leakage'):
        core.translate_subtitle_file(source,'en','ar','openrouter',cfg)
    assert len(calls)==2  # Bounded repair, never an endless model retry loop.


def test_emphasis_cleanup_fallback_translates_whole_cue_not_original_spans():
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.scheduler import translate_single_unit_segments
    unit=TranslationUnit('121',"we sure as <TAG_1>hell<TAG_2> ain't <ASS_BREAK_3>going home empty-handed!",'',
        tags={'<TAG_1>':r'{\i1}','<TAG_2>':r'{\i0}','<ASS_BREAK_3>':r'\N','__speaker__':'Commander'})
    seen=[]
    def translate(units,*args,**kwargs):
        seen.append(units[0])
        return {'121':'لن نعود إلى ديارنا خاليي الوفاض مهما كان!'}
    result=translate_single_unit_segments(unit,'en','ar','openrouter',
        {'general':{'rtl_inline_style_cleanup':'emphasis'}},translate_chunk_func=translate)
    assert len(seen)==1
    assert seen[0].text=="we sure as hell ain't going home empty-handed!"
    assert seen[0].tags['__speaker__']=='Commander'
    assert result['121'].count('<ASS_BREAK_3>')==1
    assert '<TAG_' not in result['121']
    assert '<TAG_1>' in unit.text  # Source document remains immutable.


@pytest.mark.parametrize(('target','cleanup','tag'),[
    ('ar','off',r'{\i1}'),('fr','emphasis',r'{\i1}'),('ar','emphasis',r'{\pos(10,20)}')])
def test_fallback_does_not_drop_unrequested_or_structural_controls(target,cleanup,tag):
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.scheduler import translate_single_unit_segments
    unit=TranslationUnit('1','First<TAG_1>Second','',tags={'<TAG_1>':tag})
    seen=[]
    def translate(units,*a,**k):
        seen.append(units[0].text)
        return {units[0].id:units[0].text}
    result=translate_single_unit_segments(unit,'en',target,'openrouter',
        {'general':{'rtl_inline_style_cleanup':cleanup}},translate_chunk_func=translate)
    assert seen==['First','Second']
    assert '<TAG_1>' in result['1']


def test_full_pipeline_fallback_honors_emphasis_cleanup(tmp_path,monkeypatch):
    source=tmp_path/'source.ass'
    source.write_text(
        '[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize\nStyle: Default,Arial,24\n'
        '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
        r"Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,we sure as {\i1}hell{\i0} ain't \Ngoing home empty-handed!"+'\n',encoding='utf-8')
    seen=[]
    def backend(units,*args,**kwargs):
        seen.append(units[0].text)
        assert '<TAG_' not in units[0].text
        if '<ASS_BREAK_3>' in units[0].text:
            raise ValueError('lost placeholder(s) for id1: <ASS_BREAK_3>')
        assert units[0].text=="we sure as hell ain't going home empty-handed!"
        return {units[0].id:'لن نعود إلى الوطن خاليي الوفاض!'}
    monkeypatch.setattr(core,'translate_openai_compatible',backend)
    cfg=core.default_config()
    cfg['general'].update(default_quality='balanced',rtl_inline_style_cleanup='emphasis',add_translator_note=False)
    output=core.translate_subtitle_file(source,'en','ar','openrouter',cfg)
    saved=output.read_text(encoding='utf-8-sig')
    assert seen == ["we sure as hell ain't going home empty-handed!"]  # plain sentence on the first request
    assert r'\N' in saved and r'{\i1}' not in saved


def test_numeric_notation_warning_does_not_claim_proven_meaning_change():
    from nyx_ai_translator.pipeline.qa import professional_subtitle_qa
    doc=core.parse_subtitle_text('1\n00:00:01,000 --> 00:00:04,000\nDay 2.\n','.srt')
    issues=professional_subtitle_qa(doc,{'1':'اليوم الثاني.'},mode='pro').issues
    issue=next(i for i in issues if i.code=='numeric-content-changed')
    assert 'verify the value' in issue.message
    assert 'words' in issue.message
