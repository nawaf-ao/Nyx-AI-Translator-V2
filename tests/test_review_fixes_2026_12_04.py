"""Regression tests for defects found in the 2026-12-04 independent code review."""

import json
import sqlite3
import threading
import time

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.exchange import AgentTranslationExchange, _safe_guidance
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.qa import add_translator_note_to_output
from nyx_ai_translator.projects.cast import TAG, bind_cast
from nyx_ai_translator.providers.protocol import agent_guidance_from_prompt, translation_prompt

TIMES = ["00:00:01,000 --> 00:00:03,000", "00:00:04,000 --> 00:00:06,000", "00:00:07,000 --> 00:00:09,000"]
ENGLISH = ["Where are you going tonight?", "I am going to the market with my brother.",
           "Please come back before the sun goes down."]
DOWNLOADED_AR = ["إلى أين أنت ذاهب الليلة؟", "سأذهب إلى السوق مع أخي.", "أرجوك عد قبل غروب الشمس."]
NYX_AR = ["إلى أين تذهب هذه الليلة؟", "أنا ذاهب إلى السوق مع أخي.", "من فضلك عد قبل أن تغرب الشمس."]


def _srt(lines):
    return "\n\n".join(f"{i}\n{t}\n{line}" for i, (t, line) in enumerate(zip(TIMES, lines), 1)) + "\n"


def test_folder_rerun_reuses_nyx_output_beside_a_downloaded_subtitle(tmp_path):
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    (tmp_path / "Episode.ar.srt").write_text(_srt(DOWNLOADED_AR), encoding="utf-8-sig")
    own = tmp_path / "Episode.ar.2.srt"
    own.write_text(add_translator_note_to_output(_srt(NYX_AR), "srt"), encoding="utf-8-sig")
    # Before the fix both files made the set "ambiguous": every rerun paid
    # again and saved Episode.ar.3.srt, .ar.4.srt, ...
    assert core.existing_translation_for(source, "ar", ".srt") == own


def test_conflicting_non_nyx_candidates_are_still_never_skipped(tmp_path):
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    (tmp_path / "Episode.ar.srt").write_text(_srt(DOWNLOADED_AR), encoding="utf-8-sig")
    (tmp_path / "Episode.ara.srt").write_text(_srt(NYX_AR), encoding="utf-8-sig")
    assert core.existing_translation_for(source, "ar", ".srt") is None


def test_incomplete_nyx_output_does_not_cause_a_skip(tmp_path):
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    shortened = "1\n" + TIMES[0] + "\n" + NYX_AR[0] + "\n"
    (tmp_path / "Episode.ar.srt").write_text(add_translator_note_to_output(shortened, "srt"), encoding="utf-8-sig")
    assert core.existing_translation_for(source, "ar", ".srt") is None


def test_cast_names_that_are_ordinary_words_need_capitalized_mentions():
    sheet = {"version": 1, "cast": [
        {"name": "Will", "gender": "male", "aliases": []},
        {"name": "Hope", "gender": "female", "aliases": []},
        {"name": "Nami", "gender": "female", "aliases": ["navigator"]},
    ]}
    texts = ["I will kill you.", "I hope you're not hungry.", "Will, come here!",
             "Hope is waiting outside.", "Ask the navigator.", "NAMI: Over here!"]
    units = [TranslationUnit(str(i), t, t) for i, t in enumerate(texts, 1)]
    bind_cast(units, sheet, "ar", True)
    hints = [json.loads(u.tags[TAG])["named_people"] if TAG in u.tags else None for u in units]
    assert hints == [None, None, [["Will", "male"]], [["Hope", "female"]],
                     [["Nami", "female"]], [["Nami", "female"]]]


def test_prompt_explains_cast_hints_only_when_present():
    unit = TranslationUnit("1", "Nami is here.", "Nami is here.")
    assert "cast_for_this_cue" not in translation_prompt([unit], "en", "ar")[0]["content"]
    unit.tags[TAG] = json.dumps({"named_people": [["Nami", "female"]]})
    system = translation_prompt([unit], "en", "ar")[0]["content"]
    assert "cast_for_this_cue holds approved project genders for that ID only" in system


def test_agent_guidance_carries_the_same_cue_evidence_as_an_api_prompt():
    units = [TranslationUnit("1", "Nami is here.", "Nami is here."),
             TranslationUnit("2", "I'm sorry, Mom.", "I'm sorry, Mom."),
             TranslationUnit("3", "Thanks.", "Thanks.")]
    units[0].tags[TAG] = json.dumps({"named_people": [["Nami", "female"]]})
    units[1].tags["__speaker__"] = "Telemachus"
    units[1].tags["__review_translation__"] = "آسفة يا أمي"
    units[1].tags["__review_arabic_gender__"] = "feminine form for an unresolved speaker"
    guidance = agent_guidance_from_prompt(translation_prompt(units, "en", "ar"))
    notes = json.loads(guidance["cue_notes"])
    assert set(notes) == {"1", "2"}
    assert notes["1"] == {"cast_for_this_cue": {"named_people": [["Nami", "female"]]}}
    assert notes["2"]["speaker"] == "Telemachus"
    assert notes["2"]["draft_translation"] == "آسفة يا أمي"
    assert "arabic_gender_issue" in notes["2"]
    assert "Smart Arabic agreement check" in guidance["instructions"]
    assert guidance["instructions"].rstrip().endswith("cue ID they are listed under.")


def test_agent_batch_delivers_cue_notes_end_to_end(tmp_path):
    db = tmp_path / "exchange.sqlite"
    with AgentTranslationExchange(db) as exchange:
        exchange.register_job("job-1")
    cfg = core.default_config()
    cfg.setdefault("_runtime", {})["agent_exchange"] = {"job_id": "job-1", "db_path": str(db)}
    unit = TranslationUnit("1", "Nami is here.", "Nami is here.")
    unit.tags[TAG] = json.dumps({"named_people": [["Nami", "female"]]})
    received = {}

    def connected_agent():
        for _ in range(200):
            with AgentTranslationExchange(db) as exchange:
                batch = exchange.next_batch("job-1")
                if batch:
                    received.update(batch.public()["guidance"])
                    exchange.submit(job_id="job-1", batch_id=batch.batch_id, translations={"1": "نامي هنا."})
                    return
            time.sleep(0.02)

    worker = threading.Thread(target=connected_agent)
    worker.start()
    assert core.translate_agent_assisted([unit], "en", "ar", cfg) == {"1": "نامي هنا."}
    worker.join()
    assert json.loads(received["cue_notes"]) == {"1": {"cast_for_this_cue": {"named_people": [["Nami", "female"]]}}}
    assert "Agent-assisted submission" in received["instructions"]


def test_exchange_never_truncates_cue_notes_into_invalid_json():
    with pytest.raises(ValueError, match="cue notes"):
        _safe_guidance({"cue_notes": json.dumps({"1": "x" * 70_000})})
    assert len(_safe_guidance({"instructions": "y" * 20_000})["instructions"]) == 16_000


def test_preflight_reports_srt_text_stranded_after_a_blank_line():
    text = ("1\n00:00:01,000 --> 00:00:02,000\nHello\n\nstill cue one\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nWorld\n")
    result = core.subtitle_preflight(text, core.parse_subtitle_text(text, ".srt"))
    assert result.ok
    assert any("1 SRT text line(s)" in warning for warning in result.warnings)
    clean = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n2\n00:00:03,000 --> 00:00:04,000\nWorld\n"
    assert not core.subtitle_preflight(clean, core.parse_subtitle_text(clean, ".srt")).warnings


def test_bilingual_review_connections_are_closed(tmp_path):
    from nyx_ai_translator.reports.bilingual import BilingualReview

    review = object.__new__(BilingualReview)
    review.database = tmp_path / "review.sqlite"
    with review.connect() as db:
        db.execute("CREATE TABLE t(x)")
        db.execute("INSERT INTO t VALUES(1)")
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("SELECT 1")
    with review.connect() as db:
        assert db.execute("SELECT x FROM t").fetchone() == (1,)
