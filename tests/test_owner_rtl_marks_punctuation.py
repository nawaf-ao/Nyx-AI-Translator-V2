"""Owner decision 2026-12-05 (item 5): RLE..PDF per RTL line and a simple Arabic punctuation list.

Measured on this PC: RLE..PDF showed mixed Arabic/Latin lines in the right order in PotPlayer and VLC (libass)
for SRT and ASS; the former RLM boundary marks did not.
"""
from nyx_ai_translator import core
from nyx_ai_translator.pipeline.qa import anchor_rtl_lines, arabic_script_punctuation, stabilize_rtl_bidi_presentation

RLE, PDF, RLM = "\u202b", "\u202c", "\u200f"


def test_each_rtl_line_is_wrapped_in_rle_pdf_and_it_is_idempotent():
    out = stabilize_rtl_bidi_presentation("إلى أين أنت ذاهب يا Conan?<ASS_BREAK_1>شاهدت Star Wars مرتين.", "ar")
    assert out == f"{RLE}إلى أين أنت ذاهب يا Conan؟{PDF}<ASS_BREAK_1>{RLE}شاهدت Star Wars مرتين.{PDF}"
    assert stabilize_rtl_bidi_presentation(out, "ar") == out
    # an old Nyx file with RLM boundaries is converted, not double-marked
    assert anchor_rtl_lines(f"{RLM}مرحبا.{RLM}") == f"{RLE}مرحبا.{PDF}"
    assert anchor_rtl_lines("مرحبا.", marks="rlm") == f"{RLM}مرحبا.{RLM}"


def test_arabic_punctuation_list():
    assert arabic_script_punctuation("كم? 1,000 دولار, حسنًا; نعم", "ar") == "كم؟ 1,000 دولار، حسنًا؛ نعم"
    assert arabic_script_punctuation("هل أنت Conan?", "ar") == "هل أنت Conan؟"
    assert arabic_script_punctuation("{\\pos(640,360)}هل أنت بخير?", "ar") == "{\\pos(640,360)}هل أنت بخير؟"
    # an English-only line in an Arabic cue, an English phrase mid-line, Hebrew and other targets stay as they are
    assert arabic_script_punctuation("Hello, world?<ASS_BREAK_1>مرحبا", "ar") == "Hello, world?<ASS_BREAK_1>مرحبا"
    assert arabic_script_punctuation("قال Tom, Dick and Harry", "ar") == "قال Tom, Dick and Harry"
    assert arabic_script_punctuation("שלום?", "he") == "שלום?"
    assert arabic_script_punctuation("Hello?", "fr") == "Hello?"
    assert arabic_script_punctuation("چطوری?", "fa") == "چطوری؟"


def test_output_file_gets_marks_and_arabic_punctuation_but_provider_state_does_not():
    doc = core.parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\nWhere are you going, Conan?\n", ".srt")
    translations = {"1": "إلى أين أنت ذاهب, يا Conan?"}
    output = core.rebuild_subtitle_for_target(doc, translations, "ar")
    assert f"{RLE}إلى أين أنت ذاهب، يا Conan؟{PDF}" in output
    assert translations["1"] == "إلى أين أنت ذاهب, يا Conan?"
    reread = core.parse_subtitle_text(output, ".srt")
    assert reread.units[0].text == "إلى أين أنت ذاهب، يا Conan؟"
