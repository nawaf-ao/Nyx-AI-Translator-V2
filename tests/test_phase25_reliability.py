"""Authored bilingual regression scenes (not film transcripts); episode is the hold-out unit."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import dismissed
from nyx_ai_translator.pipeline.best_review import full_review_mode, review_estimate, run_full_review
from nyx_ai_translator.projects import series

# Synthetic episodes; independent lines/scene IDs, not a statistical language quality benchmark.
SCENES = [
    ("development", "orange-crane", "en", "ar", "The crane is carrying five red boxes.", "تحمل الرافعة خمسة صناديق حمراء."),
    ("development", "north-clock", "en", "fr", "The north clock has stopped.", "L’horloge du nord s’est arrêtée."),
    ("development", "market-key", "fr", "en", "La clé du marché est verte.", "The market key is green."),
    ("heldout", "jetty-bell", "en", "ar", "Ring the bell at the jetty.", "اقرع الجرس عند الرصيف."),
    ("heldout", "copper-lake", "en", "fr", "Meet me beside the copper lake.", "Retrouve-moi près du lac de cuivre."),
    ("heldout", "amber-gate", "fr", "en", "Fermez la porte ambrée.", "Close the amber gate."),
]


def test_independent_episodes():
    halves = [{s[1] for s in SCENES if s[0] == split} for split in ("development", "heldout")]
    assert halves[0].isdisjoint(halves[1])
    assert len({s[4] for s in SCENES}) == len(SCENES)


def test_arabic_ratio_ignores_formatting_but_not_untranslated_dialogue():
    from nyx_ai_translator.pipeline.qa import validate_output
    from nyx_ai_translator.subtitles import parse_subtitle_text
    frame = '1\n00:00:01,000 --> 00:00:03,000\n<font face="Verdana"><i>{}</i></font>\n'
    doc = parse_subtitle_text(frame.format("Welcome home."), ".srt")
    for text, flagged in [("أهلا", False), ("أهلا this line is still English", True)]:
        result = validate_output(doc, frame.format(text), "ar")
        assert any("low Arabic ratio" in msg for msg in result.warnings) is flagged


@pytest.mark.parametrize("scene", SCENES, ids=[s[1] for s in SCENES])
def test_language_pair_sent_to_provider(tmp_path, monkeypatch, scene):
    _, episode, src, dst, original, translated = scene
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    forms = {"ar": "مصطلح معتمد", "fr": "terme approuvé", "en": "approved rendering"}
    for pair in (("en", "ar"), ("en", "fr"), ("fr", "en")):
        series.save_glossary("The islands", {original.split()[-1].rstrip("."): forms[pair[1]]},
                             source=pair[0], target=pair[1])
    seen = []

    def fake(url, payload, **kwargs):
        content = payload["messages"][-1]["content"]
        seen.append(content)
        items = json.loads(content.rsplit("Translate all subtitle text:\n", 1)[1])
        return {"choices": [{"message": {"content": json.dumps([{"id": i["id"], "text": translated} for i in items])}}]}
    monkeypatch.setattr(core, "json_http", fake)
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "local-test"
    cfg["general"].update(series_memory=True, show_name="The islands", translator_note=False)
    source = tmp_path / f"{episode}.{src}.srt"
    source.write_text(f"1\n00:00:01,000 --> 00:00:03,000\n{original}\n", encoding="utf-8")
    result = core.translate_subtitle_file(source, src, dst, "openrouter", cfg, resume=False)
    assert seen and forms[dst] in seen[0]
    assert not any(v in seen[0] for k, v in forms.items() if k != dst)
    out = result.read_text(encoding="utf-8-sig")
    assert translated in out and "00:00:01,000 --> 00:00:03,000" in out


def test_unassigned_terms_preview_and_migration(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    d = series.series_dir("Pilot")
    d.mkdir(parents=True)
    legacy = d / "glossary.json"
    legacy.write_text('{"Port":"port ancien"}')
    args = ["--show", "Pilot", "--source-language", "eng", "--target-language", "fr-CA", "--assign-legacy"]
    assert series.main(args + ["--preview"]) == 0 and not (d / "glossaries").exists()
    assert series.main(args) == 0
    series.save_glossary("Pilot", {"Port":"port local"}, source="English", target="fr-CA")
    assert series.main(args) == 0
    assert series.load_series("Pilot", source="en", target="fr_CA")["glossary"] == {"Port":"port local"}
    for s,t in (("auto","fr-CA"), ("fr-CA","en"), ("en","fr"), ("en","fr-FR")):
        assert not series.load_series("Pilot", source=s,target=t)["glossary"]
    assert not series.load_series("Another show", source="en", target="fr-CA")["glossary"]
    assert legacy.read_text() == '{"Port":"port ancien"}'


def test_parallel_dismissals_are_translation_specific(tmp_path):
    path = tmp_path / "warnings.sqlite"
    def key(i):
        return dismissed.warning_key("fr-CA", "Wait 10 minutes.", f"Attends {i} minutes.", "numeric")
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda i: dismissed.dismiss([key(i)], path), range(12))) == 12
    keys = dismissed.load_dismissed(path)
    assert keys == {key(i) for i in range(12)}
    assert key(20) not in keys
    assert dismissed.warning_key("fr-FR", "Wait 10 minutes.", "Attends 1 minutes.", "numeric") not in keys


def test_review_expands_without_resending(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source, output = tmp_path/"clip.en.srt", tmp_path/"clip.ar.srt"
    def make(lines):
        return "\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},990\n{text}\n" for i,text in enumerate(lines,1))
    source.write_text(make(["Are you ready?"] + ["The sun is shining."]*9), encoding="utf8")
    output.write_text(make(["هل أنت مستعد؟"] + ["الشمس مشرقة."]*9), encoding="utf8")
    seen = []
    def sender(payload):
        packet = json.loads(payload["messages"][-1]["content"])
        seen.extend(packet["ids"])
        content = {"snapshot":packet["snapshot"],"checked_ids":packet["ids"],"issues":[],"uncertain_ids":[]}
        return {"choices":[{"message":{"content":json.dumps(content)}}]}
    cfg = core.default_config()
    def run():
        return run_full_review(source, output, cfg, source_language="en",target_language="ar",sender_factory=lambda:sender)
    assert run()["selected"] == 1 and len(seen) == 1
    cfg["general"]["full_review"] = True
    assert review_estimate(10,cfg)["scope"] == "all"
    r = run()
    assert r["state"] == "complete" and r["checked"] == r["selected"] == 10
    assert len(set(seen)) == len(seen) == 10
    reused = run()
    assert reused["state"] == "complete" and len(seen) == 10
    assert reused["requests"] == reused["reported_tokens"] == reused["reported_usd"] == 0
    assert r["requests"] == 1 and r["reported_usd"] is None and r["reported_tokens"] is None
    assert full_review_mode(cfg,"balanced") == "standard"
    assert full_review_mode({"general":{}}, "balanced") == ""
