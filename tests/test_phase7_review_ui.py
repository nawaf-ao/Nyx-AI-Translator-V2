from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.reports.review_server import REVIEW_HTML, ReviewSession


def test_review_session_filters_data_edits_and_saves_separate_copy(tmp_path):
    source = tmp_path / "demo.en.srt"
    output = tmp_path / "demo.ar.srt"
    review = tmp_path / "demo.ar.review.csv"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    output.write_text("1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", encoding="utf-8")
    review.write_text("id,start,end,original,translated,severity,warnings,provider\n1,00:00:01,00:00:02,Hello,مرحبا,warning,check meaning,openrouter\n", encoding="utf-8")
    session = ReviewSession(source, output, review)
    assert session.data()["rows"][0]["severity"] == "warning"
    reviewed = session.save({"1": "أهلا"})
    assert reviewed.name == "demo.ar.reviewed.srt"
    assert "أهلا" in reviewed.read_text(encoding="utf-8")
    assert output.read_text(encoding="utf-8").endswith("مرحبا\n")
    assert "Warnings" in REVIEW_HTML and "Search" in REVIEW_HTML
    assert "data-approval-key" in REVIEW_HTML
    assert "onclick=\"action('/api/glossary'" not in REVIEW_HTML


def test_review_session_can_approve_memory_and_glossary(tmp_path):
    source = tmp_path / "demo.en.srt"
    output = tmp_path / "demo.ar.srt"
    memory = tmp_path / "tm.sqlite"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nMaya Maya\n", encoding="utf-8")
    output.write_text("1\n00:00:01,000 --> 00:00:02,000\nمايا مايا\n", encoding="utf-8")
    tm = TranslationMemory(memory)
    entry_id = tm.propose("Maya", "مايا", "en", "ar", "x")
    tm.close()
    session = ReviewSession(source, output, memory_path=memory)
    session.set_tm_status(entry_id, "approved")
    assert session.data()["translation_memory"][0]["status"] == "approved"
    data = session.data()
    session.set_glossary_status("Maya", "approved", row_id=data["glossary"][0]["row_id"],
                                revision=data["glossary_revision"], target_term="مايا", target_language="ar")
    assert session.data()["glossary"][0]["status"] == "approved"
    assert session.data()["glossary"][0]["target_term"] == "مايا"
