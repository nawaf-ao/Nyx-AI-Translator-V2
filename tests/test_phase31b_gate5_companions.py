"""Atomic companions, preflight and acceptance. Synthetic inputs and doubles only."""
import csv
import json
from types import SimpleNamespace
import zipfile

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.diagnostics import export_support_bundle
from nyx_ai_translator.projects.comparison import ComparisonManager, ComparisonPlan
from nyx_ai_translator.projects.store import ProjectStore
from nyx_ai_translator.projects.terminology import TerminologyManager
from nyx_ai_translator.storage import publication
from phase31_support import estimate_guard
from phase31b_support import translate_ten
from phase31b_gate5_support import root as root, sample


def test_independent_companions(root, monkeypatch):
    source = sample(root)
    monkeypatch.setattr(core, "analyze_glossary_local", lambda _: [
        SimpleNamespace(as_dict=lambda: {"source_term": "Beacon", "target_term": "منارة"})])
    old = [root / f"episode.fr.{ext}" for ext in ("review.csv", "glossary.json", "glossary.2.json")]
    for path in old:
        path.write_bytes(b"manual")
    with publication.collect() as evidence:
        output = translate_ten(source, review_csv=True, general={"glossary_analysis": "local"})
    assert output == root / "episode.fr.srt"
    assert evidence.paths["review"] == root / "episode.fr.review.2.csv"
    assert evidence.paths["glossary"] == root / "episode.fr.glossary.3.json"
    assert json.loads(evidence.paths["glossary"].read_bytes())[0]["source_term"] == "Beacon"
    with evidence.paths["review"].open(encoding="utf8", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 10
    assert all(path.read_bytes() == b"manual" for path in old)


def test_explicit_preflight_and_competing_writer(root):
    source = sample(root)
    event = root / "events.jsonl"
    output = root / "episode.fr.srt"
    calls = []
    with publication.event_stream(event):
        for path in (source, output, event, root / "config/config.json", root / "episode.fr.failed.srt"):
            with pytest.raises(ValueError, match="Review CSV"):
                translate_ten(source, review_csv=path, before_return=lambda: calls.append(1))
    assert not calls and not output.exists()
    csv_path = root / "report.csv"

    def compete():
        calls.append(1)
        csv_path.write_bytes(b"winner")

    with publication.collect() as evidence:
        assert translate_ten(source, before_return=compete, review_csv=csv_path, progress=lambda _: None) == output
    assert calls == [1] and csv_path.read_bytes() == b"winner"
    assert "review CSV" in evidence.warnings[0] and str(output) in evidence.warnings[0]
    assert "Beacon-SRT-10" in output.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("redirect", [True, False])
def test_overwrite_unrelated_library_file(tmp_path, monkeypatch, redirect):
    source = sample(tmp_path)
    victim = tmp_path / "library.srt"
    victim.write_bytes(b"library")
    existing = tmp_path / "episode.fr.srt"
    if redirect:
        try:
            existing.symlink_to(victim)
        except OSError:
            # Real Windows lstat reparse flag without Developer Mode.
            existing.write_bytes(b"redirect")
            original = publication._plain
            monkeypatch.setattr(publication, "_plain",
                                lambda info: info.st_ino != existing.stat().st_ino and original(info))
    else:
        existing.hardlink_to(victim)
    with pytest.raises(ValueError, match="Unsafe replacement|extra links"):
        translate_ten(source, overwrite=True, before_return=lambda: pytest.fail("dispatched"))
    assert translate_ten(source).name == "episode.fr.2.srt"
    assert victim.read_bytes() == b"library"


def test_surrogate_preserves_compatible_progress(root, monkeypatch):
    source = sample(root)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    translate = core.translate_subtitle_file
    batches = []

    def respond(units, *args, checkpoint_callback, **kwargs):
        batches.append([unit.id for unit in units])
        response = {unit.id: unit.text for unit in units}
        if len(batches) == 1:
            checkpoint_callback({"1": response["1"]})
            response["2"] = "Private dialogue\ud800"
        return response

    def run():
        return translate(source, "en", "fr", "free", cfg, resume=True, checkpoint_dir=root / "progress")

    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_units", respond)
        with pytest.raises(ValueError, match="Invalid Unicode") as error:
            run()
        assert "Private" not in str(error.value)
        assert not list(root.glob("episode.fr*"))
        assert run().exists()
    assert len(batches[0]) == 10 and batches[1] == batches[0][1:]


def test_cli_project_exports(root, monkeypatch):
    from nyx_ai_translator.projects import cast_draft, season_terms, series
    source = sample(root)
    monkeypatch.setattr(series, "load_series", lambda *a, **kw: {
        "cast": {"cast": []}, "show_name": "sample", "glossary": {}, "memory_path": root / "memory"})
    with estimate_guard():
        for module, args, filename in [
            (cast_draft, ["--input", str(source), "--local-only", "--out"], "cast.json"),
            (season_terms, [str(source), "--out"], "season.json"),
            (series, ["--show", "sample", "--export-cast"], "series.json"),
            (series, ["--show", "sample", "--source-language", "en", "--target-language", "ar",
                      "--export-glossary"], "glossary.json"),
        ]:
            destination = root / filename
            assert module.main([*args, str(destination)]) == 0
            json.loads(destination.read_bytes())
            destination.write_bytes(b"manual")
            assert module.main([*args, str(destination)]) == 1
            assert destination.read_bytes() == b"manual"


def test_exports_preserve_older_files(root):
    store = ProjectStore.create(root, "Synthetic")
    terms = TerminologyManager(store)
    plan = ComparisonPlan("sample", str(sample(root)), tuple(map(str, range(1, 11))), (), "ar", 0, {}, 0)
    manager = ComparisonManager(store)
    first = manager.create_sample(plan)
    assert manager.create_sample(plan).name == "comparison-sample.2.srt"
    assert "Beacon-SRT-10" in first.read_text(encoding="utf-8-sig")
    part = root / "support.zip.part"
    part.write_bytes(b"unrelated")
    for name, export in [
        ("doctor.json", store.export_diagnostics),
        ("terms.csv", lambda path: terms.export(path, "glossary")),
        ("support.zip", lambda path: export_support_bundle(path, log_dir=root / "logs", app_version="test")),
    ]:
        destination = root / name
        export(destination)
        data = destination.read_bytes()
        with pytest.raises((FileExistsError, ValueError)):
            export(destination)
        assert data and destination.read_bytes() == data
    assert zipfile.is_zipfile(root / "support.zip") and part.read_bytes() == b"unrelated"
