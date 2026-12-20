"""Independent byte expectations for translated and reviewed ten-cue subtitles."""
import codecs
import re

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import SubtitleDocument
from nyx_ai_translator.reports.review_server import ReviewSession
from phase31_support import FIXTURES
from phase31b_support import translate_ten


def fixture(extension):
    content = (FIXTURES / f"ten.{extension}").read_text(encoding="utf-8-sig").rstrip("\n")
    if extension == "srt":
        return content.replace("\n102\n", "\n963\n")
    if extension == "vtt":
        return content.replace("WEBVTT", "WEBVTT Synthetic\n\nSTYLE\n::cue { color: lime; }\n\nREGION\nid:footer"
                               ).replace("Beacon-VTT-1 هل", "<v Atlas>Beacon-VTT-1</v> هل", 1)
    if extension == "ass":
        content = content.replace("MarginR, MarginV, Effect, Text", "MarginR, MarginV, Custom, Effect, Text")
        content = content.replace(",0,0,0,,", ",0,0,0,KEEP,,")
    for whitespace in ("", "\t", "   "):
        content = content.replace("\nDialogue: ", "\nDialogue:" + whitespace, 1)
    return content


@pytest.mark.parametrize("extension", ["srt", "vtt", "ass", "ssa"])
@pytest.mark.parametrize("ending,final,bom", [("\n", False, False), ("\r", True, False), ("\r\n", True, True)])
def test_independent_reviewed_bytes(tmp_path, extension, ending, final, bom):
    raw = fixture(extension).replace("\n", ending) + (ending if final else "")
    original = raw.encode("utf-8-sig" if bom else "utf-8")
    source = tmp_path / f"episode.en.{extension}"
    output = tmp_path / f"episode.ar.{extension}"
    source.write_bytes(original)
    output.write_bytes(original)
    session = ReviewSession(source, output)
    assert len(session.output_doc.units) == 10
    saved = session.save({})
    assert saved.read_bytes() == codecs.BOM_UTF8 + raw.encode("utf-8")
    assert source.read_bytes() == output.read_bytes() == original


@pytest.mark.parametrize("extension", ["srt", "vtt", "ass", "ssa"])
@pytest.mark.parametrize("ending,final", [("\n", True), ("\r\n", False), ("\r", True)])
def test_translated_bytes_after_marker_and_rebuild(tmp_path, extension, ending, final):
    path = tmp_path / f"episode.en.{extension}"
    content = fixture(extension)
    source = (content.replace("\n", ending) + (ending if final else "")).encode("utf8")
    path.write_bytes(source)
    output = translate_ten(path, general={"rtl_inline_style_cleanup": "keep"})
    data = output.read_bytes()
    assert data.startswith(codecs.BOM_UTF8) and path.read_bytes() == source
    rendered = data.decode("utf-8-sig")
    assert set(re.findall(r"\r\n|\n|\r", rendered)) == {ending}
    assert rendered.endswith(ending) == final
    assert len(core.parse_subtitle_text(rendered, path.suffix).units) == 10
    # Check original shell lines directly, independent of Nyx's parser.
    for line in content.splitlines():
        if line.startswith("Dialogue:"):
            assert any(item.startswith(line.rsplit(",", 1)[0] + ",") for item in rendered.splitlines())
        elif "-->" in line or line.isdigit() or line.startswith(("card-", "NOTE", "STYLE", "REGION", "WEBVTT")):
            assert line in rendered.splitlines()
    if extension == "vtt":
        assert "<v Atlas>" in rendered and "<i>" in rendered
    if extension in ("ass", "ssa"):
        assert r"{\p1}m 7381 9274 l 5842 1637{\p0}" in rendered and r"\N" in rendered


@pytest.mark.parametrize("first,second", [("\r\n", "\n"), ("\r", "\r\n"), ("\n", "\r")])
def test_mixed_ties_use_first_then_majority(tmp_path, first, second):
    lines = fixture("srt").splitlines()
    for tied in [True, False]:
        path = tmp_path / f"mixed-{tied}.en.srt"
        endings = [first] * (len(lines) // 2 if tied else 1)
        endings.extend([second] * (len(lines) - len(endings)))
        if tied and len(lines) % 2:
            endings[-1] = ""
        path.write_bytes("".join(a + b for a, b in zip(lines, endings, strict=True)).encode())
        output = translate_ten(path).read_bytes().decode("utf-8-sig")
        assert set(re.findall(r"\r\n|\n|\r", output)) == {first if tied else second}
        assert output.endswith(("\n", "\r")) == bool(endings[-1])


def test_cp1256_output_is_bom_utf8_with_original_terminators(tmp_path):
    path = tmp_path / "arabic.en.srt"
    text = "\r\n\r\n".join(
        f"{100 + i}\r\n00:00:{2*i:02},000 --> 00:00:{2*i+1:02},000\r\nأين المحطة، يا صديقي {i}؟"
        for i in range(10)
    )
    path.write_bytes(text.encode("cp1256"))
    result = translate_ten(path, general={"input_encoding": "cp1256"}).read_bytes()
    assert result.startswith(codecs.BOM_UTF8)
    assert result.decode("utf-8-sig").endswith(text)
    assert path.read_bytes() == text.encode("cp1256")


def test_generated_document_defaults_to_lf():
    doc = SubtitleDocument("srt", ".srt", ".srt", [], [])
    assert doc.serialize("A\r\nB") == "A\nB\n"
