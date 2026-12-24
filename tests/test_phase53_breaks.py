"""Phase 53, Gate 2. All provider requests terminate in local test doubles."""

from io import BytesIO
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.providers import free, http
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from nyx_ai_translator.subtitles.credits import METADATA, SUBNYX_METADATA


M = "<ASS_BREAK_1>"
N = "<ASS_BREAK_2>"
HEADER = (
    "[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\n"
    "Style: Default,Arial,40\nStyle: Sign,Arial,40\n[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)
SAVED_HEADER = HEADER.replace("[Script Info]\n", f"[Script Info]\n; {METADATA}\n; {SUBNYX_METADATA}\n")


def config():
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False, parallel=1,
                          request_interval=0, character_name_style="off")
    for name in ("google_cloud", "azure", "deepl", "openrouter"):
        cfg["providers"][name].update(enabled=True, api_key="synthetic")
    cfg["providers"]["azure"].update(region="example", endpoint="https://azure.invalid")
    cfg["providers"]["argos"]["base_url"] = "http://localhost:8080"
    cfg["providers"]["libretranslate"]["enabled"] = True
    return cfg


def transport(monkeypatch, provider, replies):
    calls = []

    def respond(request, *, timeout):
        if provider in ("free", "google_free", "mymemory"):
            query = parse_qs(urlsplit(request.full_url).query)
            calls.append(query["q"])
            answer = replies[query["q"][0]]
            if provider == "mymemory":
                assert request.host == "api.mymemory.translated.net"
                response = {"responseData": {"translatedText": answer}}
            else:
                assert request.host == "translate.googleapis.com"  # No Free fallback.
                response = [[[answer]]]
        elif provider == "deepl":
            form = parse_qs(request.data.decode())
            calls.append(form["text"])
            response = {"translations": [{"text": replies[t]} for t in form["text"]]}
        else:
            data = json.loads(request.data)
            if provider in ("libretranslate", "argos"):
                calls.append([data["q"]])
                assert set(data) <= {"q", "source", "target", "format"}
                response = {"translatedText": replies[data["q"]]}
            elif provider == "google_cloud":
                calls.append(data["q"])
                response = {"data": {"translations": [{"translatedText": replies[t]} for t in data["q"]]}}
            elif provider == "azure":
                calls.append([row["text"] for row in data])
                response = [{"translations": [{"text": replies[row["text"]]}]} for row in data]
            else:
                assert provider == "openrouter"
                items = json.loads(data["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
                calls.append([item["text"] for item in items])
                assert [(item["id"], item["speaker"]) for item in items] == [("1", "Ari")]
                assert "0:00:03.00" not in str(data)
                answers = {item["id"]: replies[item["text"]] for item in items}
                if "response_format" not in data:
                    answers = [{"id": key, "text": value} for key, value in answers.items()]
                response = {"choices": [{"message": {"content": json.dumps(answers)}}]}
        return BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(http, "open_provider_request", respond)
    return calls


@pytest.mark.parametrize("provider", [
    "free", "google_free", "mymemory", "libretranslate", "argos", "deepl",
    "google_cloud", "azure", "openrouter",
])
def test_repeated_sign_preserves_lines_and_attempts(provider, tmp_path, monkeypatch):
    path = tmp_path / "example.en.ass"
    prefix = "Dialogue: 0,0:00:03.00,0:00:06.00,Sign,Ari,0,0,0,,"
    path.write_text(HEADER + prefix + "Stop!\\NStop!\n", encoding="utf-8")
    text = f"Stop!{M}Stop!"
    calls = transport(monkeypatch, provider, {text: f"قف!{M}قف!", "Stop!": "قف!"})
    out = core.translate_subtitle_file(path, "en", "ar", provider, config(), resume=False)
    if provider == "deepl":
        assert calls == [["Stop!"], [text]]
    elif provider in ("google_cloud", "azure", "openrouter"):
        assert calls == [[text]]
    else:
        assert calls == [[text], ["Stop!"]]
    assert out.read_text(encoding="utf-8-sig") == SAVED_HEADER + prefix + "\u202bقف!\u202c\\N\u202bقف!\u202c\n"


def test_position_style_multiple_lines_and_reflow(tmp_path, monkeypatch):
    path = tmp_path / "mix.en.ass"
    rows = [
        ("Sign", r"{\pos(10,20)}Wait!\NStop!", r"{\pos(10,20)}Attends!\NHalte!"),
        ("Default", r"Again!\NAgain!", r"Encore!\NEncore!"),
        ("Sign", r"Go!{\c&H00FF00&}\NGo!", r"Vas-y!{\c&H00FF00&}\NVas-y!"),
        ("Sign", r"One\NTwo\NOne", r"Un\NDeux\NUn"),
        ("Sign", r"\NQuiet.", r"\NSilence."),
        ("Sign", r"Morning.\N", r"Bonjour.\N"),
        ("Sign", r"{\p1}m 0 0 l 0 5 5 5{\p0}", r"{\p1}m 0 0 l 0 5 5 5{\p0}"),
    ]

    def script(column):
        return HEADER + "".join(
            f"Dialogue: 0,0:00:{i*5:02}.00,0:00:{i*5+4:02}.00,{row[0]},Bea,0,0,0,,{row[column]}\n"
            for i, row in enumerate(rows)
        )

    path.write_text(script(1), encoding="utf-8")
    replies = {
        f"Wait!{N}Stop!": f"Attends!{N}Halte!", "Stop!": "Halte!",
        "Again! Again!": "Encore! Encore!",
        f"Go!<TAG_1>{N}Go!": f"Vas-y!<TAG_1>{N}Vas-y!",
        f"One{M}Two{N}One": f"Un{M}Deux{N}Un",
        f"{M}Quiet.": f"{M}Silence.", f"Morning.{M}": f"Bonjour.{M}",
    }
    calls = transport(monkeypatch, "google_free", replies)
    out = core.translate_subtitle_file(path, "en", "fr", "google_free", config(), resume=False)
    assert calls == [[text] for text in replies]
    assert out.read_text(encoding="utf-8-sig") == script(2).replace(HEADER, SAVED_HEADER)


@pytest.mark.parametrize("ext", [".srt", ".vtt"])
def test_speaker_change_keeps_physical_break(tmp_path, monkeypatch, ext):
    path = tmp_path / ("conversation.en" + ext)
    source = "7\n00:00:04,000 --> 00:00:07,000\n- Ready?\n- Ready?\n"
    if ext == ".vtt":
        source = "WEBVTT\n\n" + source.replace(",000", ".000")
    path.write_text(source, encoding="utf-8")
    full = f"- Ready?{M}- Ready?"
    calls = transport(monkeypatch, "free", {full: f"- Prêt?{M}- Prêt?", "- Ready?": "- Prêt?"})
    out = core.translate_subtitle_file(path, "en", "fr", "free", config(), resume=False)
    assert calls == [[full], ["- Ready?"]]
    expected = source.replace("Ready?", "Prêt?").replace(
        "WEBVTT\n\n", f"WEBVTT\n\nNOTE {METADATA}\n\nNOTE {SUBNYX_METADATA}\n\n"
    )
    assert out.read_text(encoding="utf-8-sig") == expected


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("full,probe,expected", [
    ("C'est fini!|fini!", "fini!", "C'est fini!|fini!"),
    ("aba|aba", "aba", "aba|aba"),
    ("ذهب؟ | ذهب؟", " ذهب؟ ", "ذهب؟ | ذهب؟"),
    ("salut|salut encore", "salut", "salut|salut encore"),
    ("ababa|fin", "aba", "ababa|fin"),
    ("où|est la gare?", "gare", "où|est la gare?"),
    ("ici|aussi ici", "ici", "ici|aussi ici"),
    ("gauche|droite", " \t", "gauche|droite"),
    ("ici|encore \u00a0", "\u00a0", "ici|encore \u00a0"),
    ("reste|ici", "là", "reste|ici"),
    ("entrez|maintenant", "tenant", "entrez|maintenant"),
    ("reste|encore là", "là", "reste encore|là"),
    ("le train est| arrivé", "est arrivé", "le train|est arrivé"),
    ("bonjour| ici demain", "demain", "bonjour ici|demain"),
    ("|assis ici", "ici", "assis|ici"),
    ("allez là|", "là", "allez|là"),
    ("marche vite", "vite", "marche|vite"),
])
def test_only_a_unique_complete_suffix_can_move_a_break(batch, full, probe, expected):
    source = f"Stay{M}here"
    calls = []
    replies = {source: full.replace("|", M), "here": probe}

    def translate(text):
        calls.append(text)
        return [replies[t] for t in text] if batch else replies[text]

    if batch:
        result, = free.translate_batch_with_protected_markers(translate, [source], locate_breaks=True)
        assert calls == [["here"], [source]]
    else:
        result = free.translate_with_protected_markers(translate, source)
        assert calls == [source, "here"]
    assert result == expected.replace("|", M)


@pytest.mark.parametrize("provider", ["google_free", "deepl"])
@pytest.mark.parametrize("broken", [
    "ici", "ici ici", "voici", "reste\u00a0ici", "ici|", "|ici", "ici||ici", "reste|ici|ici",
    "reste<TAG_5>|ici", "reste|<TAG_3> ici",
])
def test_bad_boundaries_use_one_segment_repair_only_for_the_damaged_cue(monkeypatch, provider, broken):
    source = f"Stay{M}here"
    other = f"Go!{M}Go!"
    units = [TranslationUnit("a", source, source), TranslationUnit("b", other, other)]
    calls = transport(monkeypatch, provider, {
        source: broken.replace("|", M), "Stay": "Reste", "here": "ici",
        other: f"Allez!{M}Allez!", "Go!": "Allez!",
    })
    usage = ProviderUsage()
    result = core.translate_chunk(units, "en", "fr", provider, config(), usage=usage)
    assert result == {"a": f"Reste{M}ici", "b": f"Allez!{M}Allez!"}
    if provider == "deepl":
        assert calls == [["here", "Go!"], [source, other], ["Stay", "here"]]
    else:
        assert calls == [[source], ["here"], ["Stay"], ["here"], [other], ["Go!"]]
    assert usage.request_count == len(calls) and usage.retry_count == 0


@pytest.mark.parametrize("provider", ["google_free", "deepl"])
@pytest.mark.parametrize("target,source,fragments,expected", [
    ("fr", f"Take  <TAG_1>this<TAG_2>\t <TAG_3>map<TAG_4> now{M}Please",
     {"Take  ": "Prends", "this": "cette", "map": "carte", " now": " maintenant ", "Please": "Merci"},
     f"Prends  <TAG_1>cette<TAG_2>\t <TAG_3>carte<TAG_4> maintenant{M}Merci"),
    ("ja", f"North<INLINE_TAG_1>east<INLINE_TAG_2>{M}Exit",
     {"North": "北", "east": "東", "Exit": "出口"},
     f"北<INLINE_TAG_1>東<INLINE_TAG_2>{M}出口"),
])
def test_marker_repair_preserves_fragment_spacing(monkeypatch, provider, target, source, fragments, expected):
    healthy = f"New <TAG_1>route{N}Open"
    intact = f"Nouvel<TAG_1> itinéraire{N}Ouvert" if target == "fr" else f"新<TAG_1>ルート{N}開通"
    units = [TranslationUnit("a", source, source), TranslationUnit("b", healthy, healthy)]
    calls = transport(monkeypatch, provider, {source: "?", healthy: intact, **fragments})
    usage = ProviderUsage()
    result = core.translate_chunk(units, "en", target, provider, config(), usage=usage)
    assert result == {"a": expected, "b": intact}
    if provider == "deepl":
        assert calls == [[source, healthy], list(fragments)]
    else:
        assert calls == [[part] for part in [source, *fragments, healthy]]
    assert usage.request_count == len(calls) and usage.retry_count == 0


def test_mixed_batch_probes_only_eligible_cues_and_repairs_wrong_order(monkeypatch):
    inputs = [f"One{M}Two{N}Three", f"Wait{M}now", f"Go<TAG_1>{N}Go", "No.", f"{M}Yes.",
              f"  {M}Run!", f"<NYX_LITERAL_ab_1>Wait{M}here"]
    units = [TranslationUnit(str(i), t, t) for i, t in enumerate(inputs)]
    calls = transport(monkeypatch, "deepl", {
        inputs[0]: f"Un{N}Deux{M}Trois", inputs[1]: f"Attends{M}ici", "now": "ici",
        inputs[2]: f"Allez<TAG_1>{N}Allez", inputs[3]: "Non.", inputs[4]: f"{M}Oui.",
        inputs[5]: f"  {M}Cours!", inputs[6]: f"<NYX_LITERAL_ab_1>Reste{M}ici",
        "One": "Un", "Two": "Deux", "Three": "Trois",
    })
    result = core.translate_deepl(units, "en", "fr", config())
    assert calls == [["now"], inputs, ["One", "Two", "Three"]]
    assert list(result.values()) == [
        f"Un{M}Deux{N}Trois", f"Attends{M}ici", f"Allez<TAG_1>{N}Allez", "Non.", f"{M}Oui.",
        f"  {M}Cours!", f"<NYX_LITERAL_ab_1>Reste{M}ici",
    ]


@pytest.mark.parametrize("provider", ["google_free", "deepl"])
def test_failed_probe_is_a_provider_error(monkeypatch, provider):
    source = f"Come{M}back"
    calls = transport(monkeypatch, provider, {source: f"Viens{M}ici", "back": ""})
    with pytest.raises(ProviderError) as error:
        core.translate_chunk([TranslationUnit("a", source, source)], "en", "fr", provider, config())
    assert error.value.category == "malformed-response"
    assert calls == ([["back"]] if provider == "deepl" else [[source], ["back"]])
