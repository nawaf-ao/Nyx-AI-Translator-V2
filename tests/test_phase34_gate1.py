"""Pair selection, approval transfers and local audit, with synthetic inputs only."""
import hashlib
import json

import pytest

from phase31b_gate5_support import repo_work, sample
from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import batch_plan, preparation, quality
from nyx_ai_translator.pipeline.context import ContextState, load_glossary
from nyx_ai_translator.pipeline.scene_terms import bind_scene_terms
from nyx_ai_translator.pipeline.source_language import SourceLanguageResolution
from nyx_ai_translator.projects import ConsistencyAuditor, ProjectDefaults, ProjectStore, TerminologyManager, series


def test_legacy_translated_opening_still_aligns(tmp_path):
    from nyx_ai_translator.reports.review_server import ReviewSession

    src, dst = tmp_path / "old.en.srt", tmp_path / "old.fr.srt"
    original = core.add_translator_note_to_output("1\n00:00:07,000 --> 00:00:08,000\nWalk left.\n", "srt")
    translated = original.replace("Translated by", "Traduit par").replace("Walk left.", "Allez à gauche.")
    src.write_text(original, encoding="utf8")
    dst.write_text(translated, encoding="utf8")
    assert len(ReviewSession(src, dst).rows) == 2
    assert len(ConsistencyAuditor._documents(src, dst)[1]) == 2
    dst.write_text(translated.replace("07,000", "07,500"), encoding="utf8")
    with pytest.raises(ValueError, match="timings"):
        ReviewSession(src, dst)


def term(source="Silo", target="Grenier", **kw):
    return dict(source_term=source, target_term=target, status="approved", **kw)


def project(root):
    defaults = ProjectDefaults(source_language="en", target_languages=("fr",))
    return ProjectStore.create(root, "Fixture", defaults=defaults)


def write(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return path


def subtitle(path, line):
    path.write_text(f"1\n00:00:04,000 --> 00:00:08,000\n{line}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("name,text,hit", [
    ("Will", "I will go.", False), ("Will", "Will, wait!", True),
    ("Will", "WILL!", True), ("stone", "Stone.", True), ("Ann", "annual", False),
    ("New Port", "New<ASS_BREAK_1>Port", True), ("東京", "東京城", True),
    ("TAG", "<TAG_1>Text<TAG_2>", False),
])
def test_same_eligibility_for_prompt_and_review(name, text, hit):
    unit = TranslationUnit("1", text, text)
    glossary = {name: "X"}
    block = ContextState(glossary=glossary).build_context_block(current_units=[unit])
    assert (" = X" in block, bool(quality.matching_terms(unit, glossary))) == (hit, hit)


@pytest.mark.parametrize("reverse", [False, True])
def test_pair_selection_and_disclosure(tmp_path, monkeypatch, reverse):
    path = subtitle(tmp_path / "clip.en.srt", "I will go to Silo.")
    rows = [term(source_language="en", target_language="fr"), term(target="Wrong", target_language="ar"),
            term("Will", "Person"), term("Other", "Hidden", source_language="ja"),
            dict(term("Absent", "Never", target_language="ar"), status="rejected")]
    g = write(tmp_path / "terms.json", rows[::-1] if reverse else rows)
    before = g.read_bytes()
    cfg = core.default_config()
    cfg["general"].update(glossary=str(g), request_interval=0, default_quality="refined")
    cfg["providers"]["openrouter"].update(api_key="test", structured_replies=False)
    calls, messages, trace = [], [], {}

    def inject(url, payload, **kwargs):
        calls.append(json.dumps(payload["messages"], ensure_ascii=False))
        return {"choices": [{"message": {"content": '[{"id":"1","text":"Je vais au Grenier."}]'}}]}

    monkeypatch.setattr(core, "json_http", inject)
    preview = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("fr",))
    assert not calls
    core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, progress=messages.append, trace=trace)
    assert g.read_bytes() == before
    assert len(calls) == preview["translation_batches_per_target"] == 1
    assert "Silo = Grenier" in calls[0] and all(s not in calls[0] for s in ("Wrong", "Person", "Hidden"))
    assert preview["privacy_receipt"]["matched_glossary_terms"] == 1
    assert preview["glossary_pair_skipped"] == trace["glossary_pair_skipped"] == 2
    assert any("2" in line and "glossary languages" in line for line in messages)


def test_mixed_and_legacy_series(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source = subtitle(tmp_path / "x.srt", "Silo")
    doc = core.parse_subtitle_text(source.read_text(), ".srt")
    cfg = core.default_config()
    series.save_glossary("Test", {"Legacy": "Known"}, source="en", target="fr")
    g = write(tmp_path / "g.json", [term(source_language="en"), term("Free", "Libre", source_language="auto"),
                                    term("Foreign", "Else", target_language="ar")])
    cfg["general"].update(glossary=str(g), series_memory=True, show_name="Test")
    cfg["_runtime"] = {}
    mixed = SourceLanguageResolution("auto", "en", "content-mixed", 0.6, True)
    context = preparation.prepare_context(doc, source, None, "openrouter", cfg, mixed, "fr", "off", preview=True)[0]
    assert context.glossary == {"Free": "Libre"}
    assert series.main(["--show", "Test", "--source-language", "en", "--target-language", "fr",
                        "--import-glossary", str(g)]) == 0
    assert series.load_series("Test", source="en", target="fr")["glossary"] == {
        "Silo": "Grenier", "Free": "Libre", "Legacy": "Known"}


def test_project_default_and_existing_ar(tmp_path):
    manager = TerminologyManager(project(tmp_path))
    manager.upsert_glossary(term(target="صومعة", target_language="ar"))
    preview = manager.preview_import(write(tmp_path / "g.json", [term()]), "glossary")
    assert preview["rows"][0]["target_language"] == "fr"
    assert manager.apply_import(preview)["added"] == 1
    assert manager.upsert_glossary(term("Other")).target_language == "fr"
    before = manager.store.glossary_path.read_bytes()
    cfg = core.default_config()
    cfg["general"].update(glossary=str(manager.store.glossary_path))
    estimate = batch_plan.estimate_paths([subtitle(tmp_path / "test.srt", "Silo")], cfg, "openrouter", "en", ("fr",))
    assert estimate["glossary_pair_skipped"] == 1
    assert manager.store.glossary_path.read_bytes() == before


@pytest.mark.parametrize("extension", ["json", "csv", "tmx"])
def test_scoped_transfer(tmp_path, extension):
    src = subtitle(tmp_path / "source.en.srt", "Bell!")
    scope = dict(source_sha256=hashlib.sha256(src.read_bytes()).hexdigest(), first=1, last=1, target_language="de")
    row = term("The Bell", "Glöckchen", cue_scope=scope, approved_aliases=["Bell"], source_language="en")
    manager = TerminologyManager(project(tmp_path))
    preview = manager.preview_import(write(tmp_path / "g.json", [row]), "glossary")
    manager.apply_import(preview)
    entry = manager.glossary_entries()[0]
    manager.set_glossary_status(entry.id, "proposed")
    manager.upsert_glossary({"id": entry.id, "source_term": "The Bell", "target_term": "Glocke", "status": "approved"})
    transfer = manager.export(tmp_path / ("transfer." + extension), "glossary")
    other = TerminologyManager(project(tmp_path / "new"))
    other.apply_import(other.preview_import(transfer, "glossary"))
    loaded = TerminologyManager(ProjectStore.open(other.store.path)).glossary_entries()[0].as_dict()
    assert loaded["target_language"] == "de" and loaded["source_language"] == "en"
    assert loaded["cue_scope"] == scope and loaded["approved_aliases"] == ["Bell"]
    assert load_glossary(other.store.glossary_path) == {}
    doc = core.parse_subtitle_text(src.read_text(), ".srt")
    assert bind_scene_terms(doc, other.store.glossary_path, src, "de")
    assert json.loads(doc.units[0].tags["__scene_terms__"]) == {"Bell": "Glocke"}


@pytest.mark.parametrize("bad", [{"cue_scope": None}, {"cue_scope": {}}, {"approved_aliases": "Oops"},
                                 {"approved_aliases": [""]}, {"approved_aliases": ["X"] * 17}])
def test_invalid_scope_never_broadens(tmp_path, bad):
    manager = TerminologyManager(project(tmp_path))
    original = manager.store.glossary_path.read_bytes()
    preview = manager.preview_import(write(tmp_path / "g.json", [term(**bad)]), "glossary")
    assert not preview["ready"]
    with pytest.raises(ValueError):
        manager.apply_import(preview)
    assert manager.store.glossary_path.read_bytes() == original


def test_visible_pair_audit(tmp_path):
    store = project(tmp_path)
    manager = TerminologyManager(store)
    manager.upsert_glossary(term("Ann", "Anne", target_language="fr"))
    manager.upsert_glossary(term(target="صومعة", target_language="ar"))
    source = subtitle(tmp_path / "ep.en.srt", "An annual visit to Silo.")
    output = subtitle(tmp_path / "ep.fr.srt", "Visite.")
    assert not ConsistencyAuditor(store).audit([(source, output)])


def test_credit_alignment_and_correction_on_workspace():
    with repo_work() as root:
        store = project(root)
        TerminologyManager(store).upsert_glossary(term("Beacon", "Phare", target_language="fr"))
        auditor = ConsistencyAuditor(store)
        for suffix in (".srt", ".vtt", ".ass"):
            src = sample(root, suffix)
            out = root / ("clip.fr" + suffix)
            text = core.add_translator_note_to_output(src.read_text(encoding="utf-8-sig"), suffix)
            out.write_text(text, encoding="utf-8")
            findings = auditor.audit([(src, out)])
            row = next(f for f in findings if f.expected == "Phare")
            replacement = row.target_text.replace("Beacon", "Phare")
            assert row.cue_id != "1" and row.target_text != replacement
            edited = auditor.apply_corrections(out, {row.cue_id: replacement}, finding_ids=[row.id])
            assert edited.read_text(encoding="utf-8-sig") == text.replace(row.target_text, replacement, 1)
            assert out.read_text(encoding="utf-8") == text
            if suffix == ".srt":
                unsigned = text.replace(core.DEFAULT_TRANSLATOR_NOTE, "OTHER")
            else:
                # Either exact metadata field identifies a supported opening.
                from nyx_ai_translator.subtitles.credits import MARKERS

                unsigned = text
                for marker in MARKERS:
                    assert text.count(marker) == 1
                    out.write_text(text.replace(marker, "OTHER"), encoding="utf-8")
                    assert any(f.expected == "Phare" for f in auditor.audit([(src, out)]))
                    unsigned = unsigned.replace(marker, "OTHER")
            out.write_text(unsigned, encoding="utf-8")
            with pytest.raises(ValueError):
                auditor.audit([(src, out)])


def test_scoped_audit_review_and_safe_conflicts(tmp_path):
    from nyx_ai_translator.reports.bilingual import BilingualReview

    manager = TerminologyManager(project(tmp_path))
    path = subtitle(tmp_path / "one.en.srt", "Bell.")
    out = subtitle(tmp_path / "one.fr.2.srt", "Autre.")
    scope = dict(first=1, last=1, target_language="fr", source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    row = term("The Bell", "Cloche", source_language="en", cue_scope=scope, approved_aliases=["Bell"])
    glossary = manager.store.glossary_path
    first = manager.upsert_glossary(row)
    second = manager.upsert_glossary({**row, "cue_scope": dict(scope, source_sha256="0"*64)})
    manager.upsert_glossary({**row, "source_language": "ja", "target_term": "Excluded"})
    before = glossary.read_bytes()
    with pytest.raises(ValueError):
        manager.merge_glossary(first.id, [second.id])
    with pytest.raises(ValueError):
        manager.upsert_glossary({**row, "target_language": "ar"})
    with pytest.raises(ValueError):
        manager.apply_import(manager.preview_import(write(tmp_path / "g.json", [row, row]), "glossary"), "replace")
    assert before == glossary.read_bytes()
    review = BilingualReview(tmp_path / "review.sqlite", path, out)
    review.setup_selection(source_language="en", target_language="fr", glossary=glossary)
    assert review.bindings == {"1": {"Bell": "Cloche"}}
    audit = ConsistencyAuditor(manager.store)
    finding, = audit.audit([(path, out)])
    assert finding.expected == "Cloche"
    audit.resolve(finding.id, "dismiss")
    subtitle(out, "Encore.")
    changed, = audit.audit([(path, out)])
    assert changed.id != finding.id and audit.findings("open")[0]["id"] == changed.id
    subtitle(out, "Cloche.")
    assert not audit.audit([(path, out)])
    out.write_text(out.read_text().replace("08,000", "09,000"))
    with pytest.raises(ValueError, match="timing"):
        audit.audit([(path, out)])


def test_ambiguous_audit_and_alias_conflict(tmp_path):
    store = ProjectStore.create(tmp_path, "Fixture", defaults=ProjectDefaults(target_languages=("fr", "ar")))
    manager = TerminologyManager(store)
    entry = manager.upsert_glossary(term(approved_aliases=["Tower"], source_language="en"))
    auditor = ConsistencyAuditor(store)
    src = subtitle(tmp_path / "ep.en.srt", "Tower.")
    dst = subtitle(tmp_path / "out.srt", "Autre.")
    assert not auditor.audit([(src, dst)]) and auditor.notices
    dst = subtitle(tmp_path / "ep.fr.srt", "Autre.")
    assert auditor.audit([(src, dst)])[0].expected == "Grenier"
    assert not auditor.notices
    replacement = term(target="Other", source_language="en")
    manager.apply_import(manager.preview_import(write(tmp_path / "g.json", [replacement]), "glossary"), "replace")
    loaded, = manager.glossary_entries()
    assert loaded.id == entry.id and loaded.approved_aliases == ("Tower",)
    assert load_glossary(store.glossary_path, source_language="en", target_language="fr")["Tower"] == "Other"
    bad = [term(approved_aliases=["X"]), term("Different", "Conflict", approved_aliases=["X"])]
    with pytest.raises(ValueError, match="Conflicting"):
        load_glossary(write(tmp_path / "bad.json", bad), source_language="en", target_language="fr")


def test_candidate_pair_and_multiple_estimates(tmp_path, monkeypatch):
    from nyx_ai_translator.pipeline.glossary import job_candidates

    context = ContextState(proposed_terms=[{"source_term": "Harbour", "suggested_target": "Port", "status": "proposed"}])
    rows = [dict(source_term="Silo", status="proposed")]
    job_candidates(rows, context, "en", "fr")
    assert len(rows) == 2
    assert all((r["source_language"], r["target_language"], r["status"]) == ("en", "fr", "proposed") for r in rows)
    path = subtitle(tmp_path / "clip.en.srt", "Silo.")
    cfg = core.default_config()
    g = write(tmp_path / "g.json", [term(target_language="fr"), term("Silo", "صومعة", target_language="ar")])
    cfg["general"]["glossary"] = str(g)
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected transport"))
    result = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("fr", "ar"))
    assert result["glossary_pair_skipped"] == 2
    assert all(r["glossary_pair_skipped"] == r["matched_glossary_terms"] == 1 for r in result["target_receipts"].values())


def test_audit_arabic_prefixes_and_leftover_boundaries(tmp_path):
    store = project(tmp_path)
    manager = TerminologyManager(store)
    manager.upsert_glossary(term("London", "لندن", target_language="ar"))
    manager.upsert_glossary(term("Captain", "الكابتن", target_language="ar"))
    source = subtitle(tmp_path / "ep.en.srt", "London and Captain Rose")
    output = subtitle(tmp_path / "ep.ar.srt", "مررنا بِلَندن والكابتن Rosetta")
    auditor = ConsistencyAuditor(store)
    assert not auditor.audit([(source, output)])
    subtitle(output, "مررنا بلندن Rose")
    assert {(f.rule, f.expected) for f in auditor.audit([(source, output)])} == {
        ("approved-term-violation", "الكابتن"), ("unexpected-source-leftover", "Rose")}


@pytest.mark.parametrize("scoped", [False, True])
def test_regional_job_selects_base_and_exact_labels(tmp_path, scoped):
    from nyx_ai_translator.pipeline.glossary import global_terms, select_glossary

    path = subtitle(tmp_path / "source.srt", "Silo")
    doc = core.parse_subtitle_text(path.read_text(), ".srt")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = [term(target="Base", source_language="en", target_language="ar"),
            term(target="Regional", source_language="en-US", target_language="ar-SA")]
    if scoped:
        for row in rows:
            row["cue_scope"] = dict(first=1, last=1, source_sha256=digest, target_language=row.pop("target_language"))
    for source, target, expected, count in [
        ("en-GB", "ar-SA", "Base", 1), ("en-US", "ar-EG", "Base", 1),
        ("en", "ar", "Base", 1), ("en_us", "ar-sa", "Regional", 0),
        ("ja", "ar-SA", None, 2), ("en-US", "fr", None, 2),
    ]:
        diagnostics = {}
        selected = select_glossary(rows, source, target, diagnostics)
        assert diagnostics.get("glossary_pair_skipped", 0) == count
        if scoped:
            bind_scene_terms(doc, None, path, target, selected=selected)
            terms = json.loads(doc.units[0].tags.get("__scene_terms__", "{}"))
        else:
            terms = global_terms(selected)
        assert terms.get("Silo") == expected
