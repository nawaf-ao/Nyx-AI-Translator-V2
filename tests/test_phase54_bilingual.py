"""Bilingual folder decisions, real local publication and offline requests."""
import asyncio
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.storage import leases
from nyx_ai_translator.subtitles import credits
from test_phase23_gate2_existing_subtitles import ENGLISH, NYX, ass, nyx, srt
from test_phase33_gate2 import fields, route as offline_route, rows

route = offline_route

# Synthetic ten-cue baseline from the mixed-language reproduction.
SOURCE = [
    "We reached the station an hour before the first train.", "I left my bag in the hotel room.",
    "It was too late to go back to town.", "We waited for the next bus instead.",
    "My sister called me at the station.", "The train leaves at noon.",
    "There are ten people in the building.", "You can buy the tickets outside.",
    "We found a map inside the shop.", "Tomorrow is another day.",
]
FRENCH = [
    "Nous sommes arrivés à la gare une heure avant le premier train.",
    "J’ai laissé mon sac dans la chambre de l’hôtel.", "Il était trop tard pour retourner en ville.",
    "Nous avons attendu le prochain bus.", "Ma sœur m’a appelé à la gare.", "Le train part à midi.",
    "Il y a dix personnes dans le bâtiment.", "Vous pouvez acheter les billets à l’extérieur.",
    "Nous avons trouvé une carte dans la boutique.", "Demain est un autre jour.",
]
ARABIC = [
    "وصلنا إلى محطة القطارات قبل أن يحين موعد انطلاق أول قطار منها بساعة كاملة.",
    "تركت حقيبتي في الغرفة التي كنت أقيم فيها في الفندق.",
    "كان الوقت قد تأخر إلى حد لم يعد معه بوسعنا أن نعود أدراجنا إلى البلدة.",
    "وبدلًا من ذلك، بقينا ننتظر إلى أن تأتي الحافلة التالية.",
    "تلقيت اتصالًا هاتفيًا من أختي بينما كنت في محطة القطار.",
    "من المقرر أن ينطلق القطار من المحطة عند الساعة الثانية عشرة ظهرًا.",
    "يبلغ عدد الأشخاص الموجودين في هذا المبنى عشرة أشخاص.",
    "يمكنك أن تشتري تذاكر السفر من خارج المحطة.",
    "عثرنا على خريطة بينما كنا في داخل المتجر.",
    "عندما يحل الغد، سنكون أمام يوم جديد.",
]


def _srt(lines):
    return "\n".join(f"{i}\n00:00:{4*i:02},000 --> 00:00:{4*i+3:02},000\n{text}\n"
                     for i, text in enumerate(lines, 1))


def _paired(lines, replies):
    return [a + "\n" + b for a, b in zip(lines, replies, strict=True)]


@pytest.mark.parametrize("target,lines,replies,credit", [
    ("fr", SOURCE, FRENCH, True), ("fr", SOURCE, FRENCH, False),
    ("fr", SOURCE[:3], FRENCH[:3], True), ("ar", ENGLISH, NYX, True),
])
def test_generated_bilingual_rescan_never_resends(route, tmp_path, monkeypatch, target, lines, replies, credit):
    cfg, install, calls = route
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "private")
    folder = tmp_path / "subtitles"
    folder.mkdir()
    source = folder / "Station.en.srt"
    source.write_text(_srt(lines), encoding="utf-8")
    cfg["general"].update(bilingual_output=True, add_translator_note=credit)
    answers = dict(zip(lines, replies, strict=True))
    install(lambda req, n: rows([answers[text] for text in fields(req)["text"]]))
    first = core.translate_subtitle_file(source, "en", target, "deepl", cfg)
    output = first.rename(folder / f"Station.{target}.2.srt")
    blocks = output.read_text("utf-8-sig").strip().split("\n\n")[int(credit):]
    for i, (block, line, reply) in enumerate(zip(blocks, lines, replies, strict=True), 1):
        assert block.replace("\u202b", "").replace("\u202c", "").splitlines() == [
            str(i), f"00:00:{4*i:02},000 --> 00:00:{4*i+3:02},000", line, reply]
    assert [fields(req)["text"] for req in calls] == [lines]
    assert "context" not in fields(calls[0])
    assert core.existing_subtitle_decision(source, target).path == output
    assert not core.existing_subtitle_decision(source, target, bilingual=False).skip
    assert not core.existing_subtitle_decision(source, target, policy="never-skip", bilingual=True).skip
    before = {p: p.read_bytes() for p in folder.iterdir()}
    for overwrite in ("never", "always"):
        result, = core.translate_folder(folder, "en", target, "deepl", cfg, include_paths=[source],
                                        run_dir=tmp_path / "runs", overwrite_policy=overwrite)
        assert result.status == "skipped-existing" and result.output_path == output
    assert {p: p.read_bytes() for p in folder.iterdir()} == before
    assert len(calls) == 1


@pytest.mark.parametrize("fmt", ["srt", "ass"])
def test_generated_wrapped_bilingual_output_reopens_and_skips(route, tmp_path, fmt):
    from nyx_ai_translator.reports.review_layout import display_text

    cfg, install, calls = route
    cfg["general"].update(bilingual_output=True, add_translator_note=True, rtl_inline_style_cleanup="remove")
    build = ass if fmt == "ass" else srt
    br = r"\N" if fmt == "ass" else "\n"
    source = tmp_path / f"Timetable.en.{fmt}"
    first = f"Where are{br}you going tonight?"
    first = r"{\i1}" + first + r"{\i0}" if fmt == "ass" else "<i>" + first + "</i>"
    source.write_text(build([first, *ENGLISH[1:]]), encoding="utf-8")
    answers = dict(zip(ENGLISH, NYX, strict=True))
    install(lambda req, n: rows([answers[text] for text in fields(req)["text"]]))
    output = core.translate_subtitle_file(source, "en", "ar", "deepl", cfg)
    reopened = credits.existing_document(output)
    assert credits.authored_credit_id(reopened)
    for unit, (line, reply) in zip(reopened.units[1:], answers.items(), strict=True):
        assert " ".join(display_text(unit, fmt).split()) == line + " " + reply
    assert core.existing_subtitle_decision(source, "ar", bilingual=True).path == output
    assert [fields(req)["text"] for req in calls] == [ENGLISH]


@pytest.mark.parametrize("fmt", ["srt", "ass"])
def test_every_source_line_must_match_and_target_can_wrap(tmp_path, fmt):
    build = ass if fmt == "ass" else srt
    br = r"\N" if fmt == "ass" else "\n"
    source = tmp_path / f"Journey.en.{fmt}"
    output = tmp_path / f"Journey.ar.{fmt}"
    first = f"Where are{br}you going tonight?"
    source.write_text(build([first, *ENGLISH[1:]]), encoding="utf-8")
    styled = r"{\i1}" + first + r"{\i0}" if fmt == "ass" else "<i>" + first + "</i>"
    targets = [NYX[0].replace("تذهب", "تذهب" + br), *NYX[1:]]
    lines = [a + br + b for a, b in zip([styled, *ENGLISH[1:]], targets, strict=True)]
    output.write_text(nyx(build(lines), fmt, credit=True), encoding="utf-8")
    assert core.existing_subtitle_decision(source, "ar", bilingual=True).path == output
    source.write_text(build([first.replace("tonight", "tomorrow"), *ENGLISH[1:]]), encoding="utf-8")
    assert not core.existing_subtitle_decision(source, "ar", bilingual=True).skip


@pytest.mark.parametrize("damage", [
    "source", "missing", "mistimed", "empty-target", "wrong-target", "copied",
    "monolingual", "embedded",
])
def test_credit_does_not_authorize_bad_pairs(tmp_path, damage):
    source = tmp_path / ("Station.mkv" if damage == "embedded" else "Station.en.srt")
    output = tmp_path / "Station.fr.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    lines = _paired(SOURCE, FRENCH)
    if damage == "source":
        lines[5] = lines[5].replace("noon", "midnight")
    elif damage == "missing":
        lines.pop()
    elif damage == "empty-target":
        lines[3] = SOURCE[3]
    elif damage == "wrong-target":
        lines = _paired(SOURCE, (NYX * 4)[:10])
    elif damage == "copied":
        lines = _paired(SOURCE, SOURCE)
    elif damage == "monolingual":
        lines = FRENCH
    text = nyx(_srt(lines), "srt", credit=True)
    if damage == "mistimed":
        text = text.replace("00:00:04,000", "00:00:05,000")
    output.write_text(text, encoding="utf-8")
    for policy in ("nyx-only", "any-valid"):
        decision = core.existing_subtitle_decision(source, "fr", policy=policy, bilingual=True)
        assert not decision.skip and decision.path is None
        if damage != "embedded":
            for layout in (False, None):
                decision = core.existing_subtitle_decision(source, "fr", policy=policy, bilingual=layout)
                assert decision.skip is (damage == "monolingual")


def test_generated_shared_names_numbers_and_music_are_valid_bilingual_pairs(route, tmp_path):
    cfg, install, calls = route
    cfg["general"].update(bilingual_output=True, add_translator_note=True)
    source = tmp_path / "Station.en.srt"
    shared = ["Alicia", "2026", "♪"]
    source.write_text(_srt([*SOURCE, *shared]), encoding="utf-8")
    replies = [*FRENCH, *shared]
    install(lambda req, n: rows(replies))
    output = core.translate_subtitle_file(source, "en", "fr", "deepl", cfg)
    blocks = output.read_text("utf-8-sig").strip().split("\n\n")[1:]
    assert [block.splitlines()[2:] for block in blocks] == [[a, b] for a, b in zip([*SOURCE, *shared], replies)]
    assert core.existing_subtitle_decision(source, "fr", bilingual=True).path == output
    assert [fields(req)["text"] for req in calls] == [[*SOURCE, *shared]]


def test_different_complete_authored_pairs_skip_to_newest_on_every_scan(route, tmp_path):
    cfg, install, calls = route
    cfg["general"]["bilingual_output"] = True
    source = tmp_path / "Station.en.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    first = tmp_path / "Station.fr.srt"
    newest = tmp_path / "Station.fr.2.srt"
    text = nyx(_srt(_paired(SOURCE, FRENCH)), "srt", credit=True)
    first.write_text(text, encoding="utf-8")
    newest.write_text(text.replace("Demain", "Ce soir"), encoding="utf-8")
    os.utime(first, (1_700_000_000, 1_700_000_000))
    before = {path: path.read_bytes() for path in tmp_path.glob("*.srt")}
    for _ in range(2):
        result, = core.translate_folder(tmp_path, "en", "fr", "deepl", cfg, include_paths=[source])
        assert result.status == "skipped-existing" and result.output_path == newest
    assert not calls and before == {path: path.read_bytes() for path in tmp_path.glob("*.srt")}
    for path in (first, newest):
        path.write_text(path.read_text("utf-8").split("\n\n", 1)[1], encoding="utf-8")
    assert not core.existing_subtitle_decision(source, "fr", policy="any-valid", bilingual=True).skip


def _write_arabic_pair(tmp_path, lines):
    source = tmp_path / "Station.en.srt"
    output = tmp_path / "Station.ar.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    output.write_text(nyx(_srt(lines), "srt", credit=True), encoding="utf-8")
    return source, output


def test_complete_arabic_pairs_skip_bilingual_translation(tmp_path):
    source, output = _write_arabic_pair(tmp_path, _paired(SOURCE, ARABIC))
    decision = core.existing_subtitle_decision(source, "ar", bilingual=True)
    assert decision.skip and decision.path == output


@pytest.mark.parametrize("strong", [False, True], ids=["short", "strong"])
@pytest.mark.parametrize("layout", [True, False, None])
@pytest.mark.parametrize("damage", ["source-only", "truncated", "target-only", "alternating"])
def test_missing_arabic_target_is_not_a_complete_monolingual_output(tmp_path, layout, damage, strong):
    arabic = ARABIC if strong else (NYX * 4)[:len(SOURCE)]
    lines = _paired(SOURCE, arabic)
    if damage == "alternating":
        for index in range(1, len(lines), 2):
            lines[index] = SOURCE[index] if index % 4 == 1 else arabic[index]
    else:
        lines[3] = {"source-only": SOURCE[3], "truncated": "It was too late", "target-only": arabic[3]}[damage]
    source, output = _write_arabic_pair(tmp_path, lines)
    # Lingua versions disagree on the short mixed lines. With strong Arabic
    # evidence, prove that broken pairing alone prevents a folder skip.
    if strong and damage != "alternating":
        assert core.valid_existing_translation(output, "ar")
    assert not core.existing_subtitle_decision(source, "ar", bilingual=layout).skip


@pytest.mark.parametrize("target", ["ar", "fr"])
@pytest.mark.parametrize("layout", [True, False, None])
def test_truncated_source_phrases_do_not_count_as_translated_cues(tmp_path, target, layout):
    source = tmp_path / "Station.en.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    lines = _paired(SOURCE, FRENCH if target == "fr" else (NYX * 4)[:len(SOURCE)])
    lines[::2] = [" ".join(line.split()[:4]) for line in SOURCE[::2]]
    output = tmp_path / f"Station.{target}.srt"
    output.write_text(nyx(_srt(lines), "srt", credit=True), encoding="utf-8")
    assert not core.existing_subtitle_decision(source, target, bilingual=layout).skip


@pytest.mark.parametrize("layout", [True, False, None])
@pytest.mark.parametrize("count", [2, 3])
def test_one_paired_phrase_and_one_truncated_phrase_indicate_damage(tmp_path, layout, count):
    source = tmp_path / "Station.en.srt"
    output = tmp_path / "Station.ar.srt"
    source.write_text(_srt(SOURCE[:count]), encoding="utf-8")
    lines = [SOURCE[0] + "\n" + NYX[0], "I left my bag", *NYX[2:count]]
    output.write_text(nyx(_srt(lines), "srt", credit=True), encoding="utf-8")
    assert not core.existing_subtitle_decision(source, "ar", bilingual=layout).skip


@pytest.mark.parametrize("name,shared", [
    ("Paris", "New York"), ("Paris", "2026"), ("New York", "Le"), ("New York", "Un train"),
])
def test_one_wrapped_name_and_a_shared_prefix_can_still_be_monolingual(tmp_path, name, shared):
    source = tmp_path / "Station.en.srt"
    output = tmp_path / "Station.fr.srt"
    # The last case ends in the middle of a word and cannot be a phrase prefix.
    suffix = "eur attend." if shared == "Un train" else " is on the sign."
    source.write_text(_srt([name, shared + suffix]), encoding="utf-8")
    body = _srt([name + "\n" + FRENCH[0], shared])
    output.write_text(nyx(body, "srt", credit=True), encoding="utf-8")
    assert core.existing_subtitle_decision(source, "fr", bilingual=False).skip
    assert not core.existing_subtitle_decision(source, "fr", bilingual=True).skip


def test_evenly_mixed_layout_never_satisfies_an_explicit_bilingual_request(tmp_path):
    source = tmp_path / "Station.en.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    for start in (0, 1):
        lines = _paired(SOURCE, FRENCH)
        lines[start::2] = FRENCH[start::2]
        (tmp_path / "Station.fr.srt").write_text(nyx(_srt(lines), "srt", credit=True), encoding="utf-8")
        assert not core.existing_subtitle_decision(source, "fr", bilingual=True).skip


@pytest.mark.parametrize("suffix", [".mkv", ".sup"])
@pytest.mark.parametrize("other_track", [False, True])
def test_media_digest_alone_cannot_establish_layout_or_selected_track(tmp_path, monkeypatch, suffix, other_track):
    monkeypatch.setattr(credits, "receipt", lambda digest: None)
    source = tmp_path / ("Station" + suffix)
    source.write_bytes(b"synthetic media")
    output = tmp_path / "Station.ar.srt"
    output.write_text(srt(_paired(ENGLISH, NYX) if other_track else NYX), encoding="utf-8")
    digest = core.file_sha256(output)
    decision = core.existing_subtitle_decision(
        source, "ar", bilingual=True, verified_output=lambda path, sha: path == output and sha == digest)
    assert decision.nyx_outputs == (output,) and not decision.skip
    assert "cannot verify bilingual pairs" in decision.reason and "translating" in decision.reason


@pytest.mark.parametrize("shared", ["Paris", "2026"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_one_shared_wrapped_line_does_not_make_a_monolingual_file_bilingual(tmp_path, shared, wrapped):
    source = tmp_path / "Station.en.srt"
    output = tmp_path / "Station.fr.srt"
    source.write_text(_srt([shared, *SOURCE]), encoding="utf-8")
    translations = [text.replace(" ", "\n", 1) for text in FRENCH] if wrapped else FRENCH
    body = _srt([shared + "\nLa ville lumière.", *translations])
    output.write_text(nyx(body, "srt", credit=True), encoding="utf-8")
    assert core.valid_existing_translation(output, "fr")
    assert not core.existing_subtitle_decision(source, "fr", bilingual=True).skip
    assert core.existing_subtitle_decision(source, "fr", bilingual=False).path == output
    assert core.existing_subtitle_decision(source, "fr").path == output


def test_uncredited_pairs_require_current_provenance_and_unchanged_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(credits, "receipt", lambda digest: None)
    source = tmp_path / "Station.en.srt"
    output = tmp_path / "Station.fr.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    text = _srt(_paired(SOURCE, FRENCH))
    output.write_text(text, encoding="utf-8")
    digest = core.file_sha256(output)

    def decide(verified=None, policy="nyx-only"):
        return core.existing_subtitle_decision(source, "fr", policy=policy, verified_output=verified, bilingual=True)

    assert not decide().skip and decide(policy="any-valid").skip
    assert decide(lambda path, sha: path == output and sha == digest).skip
    output.write_text(text.replace("Demain", "Ce soir"), encoding="utf-8")
    assert not decide(lambda _, sha: sha == digest).skip

    def replaced(path, sha):
        path.write_text(_srt(SOURCE), encoding="utf-8")
        return True

    assert not decide(replaced).skip


@pytest.mark.parametrize("requested", [True, False, None])
def test_layout_in_web_and_agent_folder_inspection(tmp_path, requested):
    source = tmp_path / "Station.en.srt"
    source.write_text(_srt(SOURCE), encoding="utf-8")
    (tmp_path / "Station.fr.srt").write_text(nyx(_srt(_paired(SOURCE, FRENCH)), "srt", credit=True),
                                            encoding="utf-8")
    layout = {} if requested is None else {"bilingual": requested}
    payload = {"target_language": "fr", "source_language": "en", **layout}
    cfg = core.default_config()
    cfg["general"]["bilingual_output"] = True
    spec = GuiJobSpec.from_request(dict(input_path=str(tmp_path), input_mode="folder", target_languages=["fr"], **layout))
    effective = GuiJobService._configured_copy(spec, cfg)["general"]["bilingual_output"]
    assert effective is bool(requested)
    app = create_app(session_token="inspect", config_loader=lambda: cfg)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        preview = client.post("/api/folders/discover", json=dict(payload, path=str(tmp_path))).json()
    item = next(row for row in preview["items"] if row["name"] == source.name)
    assert (item["status"] == "skipped-existing") is effective
    service = AgentService(config_loader=lambda: cfg, allowed_roots=[tmp_path])
    report, status = service.execute(AgentRequest(AgentAction.INSPECT, dict(payload, input_path=str(tmp_path))))
    assert status == 0
    rows = report.result["existing_subtitles"]["decisions"]
    decision = next(row for row in rows if Path(row["path"]).name == source.name)
    assert decision["skip"] is effective and decision["reason"] == item["existing"]["reason"]
    server = build_server(lambda: service)
    _, response = asyncio.run(server.call_tool("nyx_inspect_input", {
        "input_path": str(tmp_path), "target_language": "fr", **layout,
    }))
    assert response["usage"]["provider_requests"] == 0
    assert response["result"]["existing_subtitles"]["decisions"] == rows
