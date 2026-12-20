import json
import subprocess

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.media.tools import run_command
from nyx_ai_translator.providers.protocol import parse_json_mapping


def test_gui_preflight_counts_matching_cast_without_disclosing_names(tmp_path):
    from nyx_ai_translator.gui.app import _estimate_units
    from nyx_ai_translator.projects.cast import review_sheet
    from nyx_ai_translator.projects.store import ProjectStore

    store = ProjectStore.create(tmp_path, "One Piece")
    sheet = [{"name": "Nami", "gender": "female"}]
    review_sheet(store, sheet, review_sheet(store, sheet)["approval"])
    p = tmp_path / "tiny.en.srt"
    p.write_text("1\n00:00:01,000 --> 00:00:02,000\nNami is here.\n", encoding="utf-8")
    options = dict(target_count=1, batch_tokens=500, context_token_budget=0,
                   context="", glossary_analysis="off", quality="balanced", project_path=str(store.path))
    for provider, count in [("openrouter", 1), ("google_free", 0)]:
        receipt = _estimate_units([p], provider=provider, **options)["privacy_receipt"]
        assert receipt["cast_cues"] == count
        assert "Nami" not in json.dumps(receipt)


def test_utf8_probe_noise(monkeypatch):
    def fake(*args, **kwargs):
        return subprocess.CompletedProcess(
            [], 0, '{"title":"東京 مرحبا"}'.encode(), b"\xff"
        )

    monkeypatch.setattr(subprocess, "run", fake)
    result = run_command(["ffprobe", "-of", "json"])
    assert json.loads(result.stdout)["title"] == "東京 مرحبا"
    assert result.stderr == "\ufffd"


def test_corrupt_structured_stdout(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, b'"\xff"', b""),
    )
    with pytest.raises(RuntimeError, match="UTF-8"):
        run_command(["mkvmerge", "-J"])


@pytest.mark.parametrize("ext", ["srt", "ass"])
def test_literal_alias_batch(tmp_path, ext):
    from test_phase23_gate2_existing_subtitles import NYX, ass, srt

    source = tmp_path / "[Group] Episode.mkv"
    source.touch()
    target = tmp_path / f"[Group] Episode.ara.2.{ext}"
    # Discovery validates and identifies the same bytes. Use playable Arabic
    # cues so the alias exercises real language and format checks as well.
    target.write_bytes((srt(NYX) if ext == "srt" else ass(NYX)).encode())
    assert core.existing_translation_for(source, "ar", "." + ext) == target
    assert core.discover_batch_inputs(tmp_path, "ar") == [source]
    conflicting = tmp_path / f"[Group] Episode.ar.{ext}"
    conflicting.write_bytes(b"other")
    assert core.existing_translation_for(source, "ar", "." + ext) is None
    target.rename(tmp_path / f"[Group] Episode 2.ar.{ext}")
    assert core.existing_translation_for(source, "ar", "." + ext) is None


def test_shortened_existing_output_is_not_complete(tmp_path):
    src = tmp_path / "episode.en.srt"
    output = tmp_path / "episode.ara.srt"
    cue1 = "1\n00:00:00,000 --> 00:00:01,000\n"
    cue2 = "2\n00:00:02,000 --> 00:00:03,000\n"
    src.write_text(cue1 + "Hello\n\n" + cue2 + "Welcome.", encoding="utf-8")
    output.write_text(cue1 + "مرحبا بالعالم", encoding="utf-8")
    assert core.existing_translation_for(src, "ar", ".srt") is None


def test_repair_keeps_quoted_dialogue():
    dialogue = 'لي، "a,}" and ,] <ASS_BREAK_1>'
    raw = '[{"id":"1","text":' + json.dumps(dialogue) + ",}, ]"
    assert parse_json_mapping(raw, ["1"]) == {"1": dialogue}
    assert parse_json_mapping('{"1":"ok",}', ["1"]) == {"1": "ok"}
    for broken in ('{"1":"ok",', '{"1":"a","1":"b",}', "[,]", '{"1":"ok",,}'):
        with pytest.raises(ValueError):
            parse_json_mapping(broken, ["1"])


def test_cast_approval_scope_and_cache(tmp_path):
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.projects.store import ProjectStore
    from nyx_ai_translator.projects.cast import TAG, bind_cast, read_sheet, review_sheet
    from nyx_ai_translator.pipeline.memory import context_fingerprint

    a = ProjectStore.create(tmp_path, "Series A")
    b = ProjectStore.create(tmp_path, "Series B")
    raw = [
        {"name": "Nami", "gender": "female", "aliases": ["Navigator"]},
        {"name": "Luffy", "gender": "male"},
    ]
    preview = review_sheet(a, raw + raw[:1])
    assert preview["duplicates"] == 1 and not read_sheet(a)["cast"]
    with pytest.raises(ValueError, match="Preview"):
        review_sheet(b, raw, preview["approval"])
    with pytest.raises(ValueError, match="Conflicting"):
        review_sheet(a, raw + [{"name": "Navigator", "gender": "unknown"}])
    review_sheet(a, raw, preview["approval"])
    cues = [
        TranslationUnit(str(i), s, s)
        for i, s in enumerate(["Nami is here.", "You deserve this.", "Thanks."])
    ]
    cues[1].tags["__speaker__"] = "Luffy"
    before = context_fingerprint(cues, 0)
    for lang in ("ar", "fr"):
        assert bind_cast(cues, read_sheet(a), lang, True)
        assert json.loads(cues[0].tags[TAG]) == {"named_people": [["Nami", "female"]]}
        assert json.loads(cues[1].tags[TAG]) == {
            "speaker_only_not_addressee": ["Luffy", "male"]
        }
        assert TAG not in cues[2].tags and before != context_fingerprint(cues, 0)
    for sheet, target, capable in [
        (read_sheet(a), "ja", True),
        (read_sheet(a), "ar", False),
        (read_sheet(b), "ar", True),
    ]:
        assert not bind_cast(cues, sheet, target, capable) and not any(
            TAG in u.tags for u in cues
        )
    removal = review_sheet(a, [])
    assert removal["changes"]["removed"] == ["Luffy", "Nami"]
    review_sheet(a, [], removal["approval"])
    with pytest.raises(ValueError):
        review_sheet(a, [], removal["approval"])
