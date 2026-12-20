import pytest

from nyx_ai_translator.pipeline import sentence_style as sf
from nyx_ai_translator.subtitles import parse_subtitle_text


def cue(style, line=r"Everyone\Nis waiting.", speaker="Sam", effect=""):
    doc = parse_subtitle_text(
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:01.00,0:00:03.00,{style},{speaker},0,0,0,{effect},{line}", ".ass"
    )
    return doc.units[0]


@pytest.mark.parametrize("style", ["ABMainTop", "ABFlashback", "Main - Top + Italics", "Alt",
                                   "Overlap", "Default2", "Studio_Dialogue_3", "XYItalicTop"])
def test_dialogue_variants(style):
    u = cue(style)
    plan = sf.plan(u)
    assert plan and plan.plain == "Everyone is waiting."
    for text in ("الجميع في الانتظار.", "Everyone is waiting.", "みんな待ってるよ。"):
        restored, lost = sf.restore(plan, text)
        assert not lost and restored.replace(plan.breaks[0], "" if " " not in text else " ") == text


@pytest.mark.parametrize("style", ["Sign_Main", "OPMain", "Main ED", "EndCreditsMain", "Default Song",
                                   "Main_Karaoke", "EpisodeTitleItalic", "AltTypeset", "Poster", "Other"])
def test_excluded_styles(style):
    assert sf.plan(cue(style)) is None


@pytest.mark.parametrize("kwargs", [
    {"speaker": ""}, {"speaker": "txt"}, {"effect": "Banner"},
    {"line": r"{\pos(50,60)}Here\Nnow"}, {"line": r"A\NB\NC"}, {"line": r"A\N- B"},
    {"line": r"Look {\i1}here{\i0}\Nnow"}, {"line": r"A\N♫ B"}, {"line": r"A\N\NB"},
])
def test_excluded_structures(kwargs):
    assert sf.plan(cue("XYMain", **kwargs)) is None
