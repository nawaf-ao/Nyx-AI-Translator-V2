"""Gate 0B source publication and managed OCR cleanup, entirely in temporary storage."""

import codecs
import csv
import errno
from functools import wraps
import json
import os
import shutil
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core, data_lifecycle
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import ValidationResult
from nyx_ai_translator.ocr.config import OcrSettings, default_component_dir
from nyx_ai_translator.storage import publication
from phase31_support import cue_signature, estimate_guard, source_hash
from phase31b_support import managed_cache, managed_download


def link_directory(target, link):
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    assert link.samefile(target)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "episode.ar.srt"
    path.write_text("\n\n".join(
        f"{100+i}\n00:00:{i*2:02},000 --> 00:00:{i*2+1:02},000\n<i>Where is train {i}?</i>"
        for i in range(1, 11)
    ) + "\n", encoding="utf-8")
    before = (source_hash(path), cue_signature(path))
    yield path
    assert (source_hash(path), cue_signature(path)) == before
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.fixture
def translation(monkeypatch, tmp_path):
    calls, messages = [], []
    cfg = core.default_config()
    cfg["general"]["rtl_inline_style_cleanup"] = "keep"
    cfg["general"].update(add_translator_note=False, default_quality="fast")
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    translate = core.translate_subtitle_file

    def inject(units, *args, **kwargs):
        calls.extend(unit.id for unit in units)
        return {unit.id: unit.text.replace("Where is train", "أين القطار").replace("?", "؟") for unit in units}

    def run(path, **options):
        with estimate_guard(), pytest.MonkeyPatch.context() as patch:
            patch.setattr(core, "translate_units", inject)
            return translate(path, "en", "ar", "free", cfg, progress=messages.append, **options)

    return run, calls, messages


@pytest.mark.parametrize(("overwrite", "occupied"), [(True, False), (True, True), (False, True)])
def test_numbered_output_retains_translation_and_structure(source, translation, overwrite, occupied):
    run, calls, messages = translation
    second = source.with_name("episode.ar.2.srt")
    if occupied:
        second.write_bytes(b"keep")
    expected = source.with_name("episode.ar.3.srt") if occupied else second
    assert core.make_output_path(source, "ar", ".srt", overwrite) == expected
    output = run(source, overwrite=overwrite)
    assert output == expected
    assert calls == [str(i) for i in range(1, 11)]
    assert output.read_bytes().startswith(codecs.BOM_UTF8)
    assert cue_signature(output) == cue_signature(source)
    text = output.read_text(encoding="utf-8-sig")
    assert text.count("<i>") == text.count("</i>") == text.count("أين القطار") == 10
    warning = next(m for m in messages if m.startswith("Warning: preserved"))
    assert str(expected) in warning and "Where is train" not in warning
    if occupied:
        assert second.read_bytes() == b"keep"


def test_concurrent_creator_keeps_numbered_file(source, translation, monkeypatch):
    run, calls, messages = translation
    publish = publication._publish_no_clobber
    second = source.with_name("episode.ar.2.srt")

    def race(staged, target):
        if target == second:
            with target.open("xb") as stream:
                stream.write(b"other job")
        publish(staged, target)

    monkeypatch.setattr(publication, "_publish_no_clobber", race)
    chosen = run(source, overwrite=True)
    assert chosen.name == "episode.ar.3.srt" and second.read_bytes() == b"other job"
    assert len(calls) == 10 and "أين القطار" in chosen.read_text(encoding="utf-8-sig")
    assert any("Warning:" in m and str(chosen) in m for m in messages)


@pytest.mark.parametrize("code", sorted({errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}))
def test_linkless_posix_volume_recovers_without_partial_output(source, translation, monkeypatch, code):
    other = source.with_name("other.en.srt")
    other.write_bytes(source.read_bytes())

    def unsupported(*args):
        raise OSError(code, "hard links unavailable")

    monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(publication, "exclusive_move", unsupported)
    monkeypatch.setattr(os, "link", unsupported)
    with pytest.raises(OSError, match="saved for recovery") as error:
        translation[0](other, overwrite=False)
    assert not other.with_name("other.ar.srt").exists()
    assert other.read_bytes() == source.read_bytes()
    assert_recovery(source, source.parent, error.value)


def test_linkless_volume_skips_competing_creator(source, translation, monkeypatch):
    second = source.with_name("episode.ar.2.srt")

    def unsupported(staged, destination):
        if destination == second:
            with destination.open("xb") as handle:
                handle.write(b"other job")
        raise PermissionError(errno.EPERM, "no links")

    monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(publication, "exclusive_move", unsupported)
    monkeypatch.setattr(os, "link", unsupported)
    with pytest.raises(OSError, match="saved for recovery") as error:
        translation[0](source, overwrite=True)
    assert second.read_bytes() == b"other job" and len(translation[1]) == 10
    assert not source.with_name("episode.ar.3.srt").exists()
    assert_recovery(source, source.parent, error.value)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows no-replace rename")
def test_windows_share_denies_link_but_allows_rename(source, translation, monkeypatch):
    second = source.with_name("episode.ar.2.srt")
    second.write_bytes(b"keep")

    def denied(*args):
        raise OSError(errno.EACCES, "access denied", None, 5)

    monkeypatch.setattr(os, "link", denied)
    output = translation[0](source, overwrite=True)
    assert output.name == "episode.ar.3.srt" and second.read_bytes() == b"keep"
    assert cue_signature(output) == cue_signature(source)
    assert not list(source.parent.glob("*.recovery"))


def assert_recovery(source, folder, error):
    matches = list(folder.glob("*.srt.recovery")) or list(folder.glob(".nyx-*.pending"))
    recovered, = matches
    assert str(recovered) in str(error) and "أين القطار" not in str(error)
    assert recovered.read_bytes().startswith(codecs.BOM_UTF8)
    assert recovered.read_text(encoding="utf-8-sig").count("أين القطار") == 10
    checked = source.with_name("checked.srt")
    checked.write_bytes(recovered.read_bytes())
    assert cue_signature(source) == cue_signature(checked)


def test_unsupported_removal_preserves_translation_and_recovery(source, translation, monkeypatch):
    monkeypatch.setattr(data_lifecycle.removal, "supported", lambda: False)
    output = translation[0](source, overwrite=False)
    original = output.read_bytes()
    assert cue_signature(output) == cue_signature(source)

    def denied(*args):
        raise PermissionError("publication denied")

    monkeypatch.setattr(publication, "_publish_no_clobber", denied)
    with pytest.raises(PermissionError, match="saved for recovery") as error:
        translation[0](source, overwrite=False)
    assert output.read_bytes() == original
    assert_recovery(source, source.parent, error.value)


def test_publication_error_never_falls_back_to_overwriting_source(source, translation, monkeypatch):
    attempts = []
    publish = publication._publish_no_clobber
    output = source.resolve().with_name("episode.ar.2.srt")

    def denied(staged, target):
        if target != output and target.suffix != ".recovery":
            return publish(staged, target)
        attempts.append(target.suffix)
        raise PermissionError("synthetic publication failure with private content")

    monkeypatch.setattr(publication, "_publish_no_clobber", denied)
    if os.name == "nt":
        # Windows recovery uses a no-replace rename directly.
        rename = os.rename

        def deny_recovery(staged, target, *args, **kwargs):
            if Path(target).suffix == ".recovery":
                return denied(staged, target)
            return rename(staged, target, *args, **kwargs)

        monkeypatch.setattr(os, "rename", deny_recovery)
    with pytest.raises(PermissionError, match="saved for recovery") as error:
        translation[0](source, overwrite=True)
    assert attempts == [".srt", ".recovery"]
    assert not list(source.parent.glob("*.recovery"))
    assert not output.exists()
    assert "private content" not in str(error.value)
    assert_recovery(source, source.parent, error.value)


def test_partial_exclusive_copy_keeps_completed_stage(source, translation, monkeypatch):
    def unsupported(*args):
        raise PermissionError(errno.EPERM, "no links")

    def no_copy(*args):
        pytest.fail("exclusive copy must never expose a partial destination")

    monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(publication, "exclusive_move", unsupported)
    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(shutil, "copyfileobj", no_copy)
    with pytest.raises(OSError, match="saved for recovery") as error:
        translation[0](source, overwrite=True)
    assert not source.with_name("episode.ar.2.srt").exists()
    assert_recovery(source, source.parent, error.value)


def test_failed_authorized_replace_retains_both_files(source, translation, monkeypatch):
    other = source.with_name("other.en.srt")
    other.write_bytes(source.read_bytes())
    target = other.with_name("other.ar.srt")
    target.write_bytes(b"existing")
    replace = os.replace

    def denied(staged, destination):
        if destination == target:
            raise PermissionError("locked")
        replace(staged, destination)

    monkeypatch.setattr(os, "replace", denied)
    with pytest.raises(PermissionError, match="saved for recovery") as error:
        translation[0](other, overwrite=True)
    assert target.read_bytes() == b"existing" and other.read_bytes() == source.read_bytes()
    assert_recovery(source, source.parent, error.value)


@pytest.mark.parametrize("local_available", [True, False])
def test_staging_failure_tries_local_recovery_or_reports_loss(source, translation, monkeypatch, local_available):
    write = publication.Stage.write
    recovery = core.config_dir() / "recovery"

    def full(path, data):
        if path.parent != recovery or not local_available:
            raise OSError(errno.ENOSPC, "full")
        return write(path, data)

    monkeypatch.setattr(publication.Stage, "write", staticmethod(full))
    message = "saved for recovery" if local_available else "No complete copy could be saved"
    with pytest.raises(OSError, match=message) as error:
        translation[0](source, overwrite=True)
    assert len(translation[1]) == 10
    if local_available:
        assert_recovery(source, recovery, error.value)
    else:
        assert not list(source.parent.rglob("*.recovery"))


def test_invalid_publish_name_keeps_validation_status_and_translation(source):
    with pytest.raises(OSError, match="saved for recovery") as error:
        core._publish_translation(source, source, "bad/name", ".failed.srt", "synthetic", False, None, {})
    recovered, = source.parent.glob("*.failed.srt.recovery")
    assert str(recovered) in str(error.value)
    assert recovered.read_text(encoding="utf-8-sig") == "synthetic"


def test_recovery_message_redacts_credentials_in_path(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "fixture-credential"
    folder = tmp_path / "fixture-credential"
    folder.mkdir()
    path = folder / "input.en.srt"
    path.write_bytes(b"original")

    publish = publication._publish_no_clobber
    target = folder.resolve() / "input.ar.srt"

    def denied(staged, destination):
        if destination == target:
            raise PermissionError("fixture-credential")
        return publish(staged, destination)

    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(publication, "_publish_no_clobber", denied)
    with pytest.raises(PermissionError, match="REDACTED") as error:
        core._publish_translation(path, path, "ar", ".srt", "synthetic", False, None, cfg)
    assert "fixture-credential" not in str(error.value)
    assert path.read_bytes() == b"original" and not target.exists()
    recovered, = folder.glob("*.recovery")
    assert recovered.read_bytes() == "synthetic".encode("utf-8-sig")


@pytest.mark.parametrize("overwrite", [True, False])
def test_distinct_destination_respects_overwrite(source, translation, overwrite):
    other = source.with_name("other.en.srt")
    other.write_bytes(source.read_bytes())
    first = other.with_name("other.ar.srt")
    first.write_bytes(b"keep")
    chosen = translation[0](other, overwrite=overwrite)
    assert chosen.name == ("other.ar.srt" if overwrite else "other.ar.2.srt")
    assert "أين القطار" in chosen.read_text(encoding="utf-8-sig")
    if not overwrite:
        assert first.read_bytes() == b"keep"


@pytest.mark.parametrize("linked_source", ["parsed", "original"])
def test_derived_translation_protects_both_sources(source, translation, linked_source):
    original = source.with_name("video.mkv")
    original.write_bytes(b"synthetic media")
    first = source.with_name("video.ar.srt")
    first.hardlink_to(source if linked_source == "parsed" else original)
    before = source_hash(first)
    out = translation[0](source, output_base=original, overwrite=True)
    assert out.name == "video.ar.2.srt" and source_hash(first) == before
    assert original.read_bytes() == b"synthetic media"
    assert cue_signature(out) == cue_signature(source)


def test_failed_output_numbered_without_overwrite(source, translation, monkeypatch):
    failed = source.with_name("episode.ar.failed.srt")
    failed.write_bytes(b"previous failure")
    monkeypatch.setattr(core, "validate_output", lambda *a, **kw: ValidationResult(False, ["synthetic failure"]))
    with pytest.raises(RuntimeError, match=r"episode\.ar\.2\.failed\.srt"):
        translation[0](source, overwrite=False)
    assert failed.read_bytes() == b"previous failure"
    assert cue_signature(source.with_name("episode.ar.2.failed.srt")) == cue_signature(source)


def test_failed_extension_cannot_alias_source(source, translation, monkeypatch):
    original = source.with_name("video.mkv")
    original.write_bytes(b"synthetic media")
    failed = source.with_name("video.ar.failed.srt")
    failed.hardlink_to(source)
    monkeypatch.setattr(core, "validate_output", lambda *a, **kw: ValidationResult(False, ["synthetic failure"]))
    with pytest.raises(RuntimeError, match=r"video\.ar\.2\.failed\.srt"):
        translation[0](source, output_base=original, overwrite=True)
    assert failed.samefile(source)
    assert source.with_name("video.ar.2.failed.srt").read_bytes().startswith(codecs.BOM_UTF8)


@pytest.mark.parametrize("alias", ["same", "relative", "hardlink", "redirect", "case"])
def test_explicit_review_alias_refused_before_dispatch(source, translation, monkeypatch, alias):
    monkeypatch.chdir(source.parent)
    review = source
    if alias == "relative":
        Path("child").mkdir()
        review = Path("child") / ".." / source.name
    elif alias == "hardlink":
        review = Path("other.csv")
        review.hardlink_to(source)
    elif alias == "redirect":
        link = source.parent / "redirect"
        child = source.parent / "child"
        child.mkdir()
        alias_file = child / source.name
        alias_file.hardlink_to(source)
        link_directory(child, link)
        review = link / source.name
    elif alias == "case":
        review = source.with_name(source.name.upper())
        if not review.exists():
            assert not core._aliases_source(review, (source,))
            return
    with pytest.raises(ValueError, match="Review CSV"):
        translation[0](source, review_csv=review)
    assert translation[1] == []


@pytest.mark.parametrize("suffix", [".srt", ".mkv", ".sup"])
def test_review_original_refused_before_preparation(source, suffix):
    original = source.with_suffix(suffix)
    if original != source:
        original.write_bytes(b"synthetic input")
    digest = source_hash(original)
    entry = core.translate_input_file
    with estimate_guard(), pytest.raises(ValueError, match="Review CSV"):
        entry(original, "en", "ar", "free", core.default_config(), review_csv=str(original))
    assert digest == source_hash(original)


@pytest.mark.parametrize("which", ["parsed", "original"])
def test_explicit_csv_protects_derived_sources(source, translation, which):
    media = source.with_name("video.mkv")
    media.write_bytes(b"synthetic input")
    with pytest.raises(ValueError, match="Review CSV"):
        translation[0](source, output_base=media, review_csv=source if which == "parsed" else media)
    assert translation[1] == [] and media.read_bytes() == b"synthetic input"


@pytest.mark.parametrize("automatic", [False, True])
def test_review_target_changed_during_staging_is_rechecked(source, translation, monkeypatch, automatic):
    target = source.with_name("episode.ar.2.review.csv" if automatic else "report.csv")
    def redirect(event, path):
        if event == "before_publish" and path == target:
            target.hardlink_to(source)

    monkeypatch.setattr(publication, "_hook", redirect)
    with publication.collect() as evidence:
        translation[0](source, review_csv=True if automatic else target, overwrite=True)
    if automatic:
        assert evidence.paths["review"] == target.with_suffix(".2.csv")
    else:
        assert "review" not in evidence.paths and "review CSV" in evidence.warnings[0]
    assert target.samefile(source)
    assert source.with_name("episode.ar.2.srt").is_file()


def test_distinct_review_csv_still_writes_utf8(source, translation):
    review = source.with_name("report.csv")
    review.write_bytes(b"old report")
    with pytest.raises(ValueError, match="Review CSV"):
        translation[0](source, review_csv=review)
    assert review.read_bytes() == b"old report" and not translation[1]
    review = source.with_name("fresh.csv")
    translation[0](source, review_csv=review)
    with review.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 10 and "أين القطار" in rows[0]["translated"]


def test_last_moment_destination_link_cannot_truncate_source(source, translation, monkeypatch):
    review = source.with_name("report.csv")
    original = publication._publish_no_clobber
    before = source.read_bytes()

    def swap(staged, destination):
        if destination == review:
            review.hardlink_to(source)
        original(staged, destination)

    monkeypatch.setattr(publication, "_publish_no_clobber", swap)
    translation[0](source, review_csv=review)
    assert review.samefile(source) and source.read_bytes() == before
    assert any("Could not save review CSV" in line for line in translation[2])


def test_fallback_warning_redacts_configured_credentials(tmp_path):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "fixture-credential"
    path = tmp_path / "fixture-credential.ar.srt"
    path.write_bytes(b"untouched")
    messages = []
    output = core._publish_translation(path, path, "ar", ".srt", "synthetic", True, messages.append, cfg)
    assert output.name == "fixture-credential.ar.2.srt"
    assert "fixture-credential" not in messages[0] and "[REDACTED].ar.2.srt" in messages[0]
    assert path.read_bytes() == b"untouched"


@pytest.fixture
def managed(tmp_path, monkeypatch):
    data = tmp_path / "app-data"
    monkeypatch.setenv("LOCALAPPDATA", str(data))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(data_lifecycle, "default_playback_cache_root", lambda: tmp_path / "playback")
    root = default_component_dir()
    assert root.resolve().is_relative_to(tmp_path.resolve())
    return root


def ocr_entry(cfg, category):
    inventory = data_lifecycle.inventory(core.config_dir(), cfg)
    return next(item for item in inventory["entries"] if item["id"] == category)


def cleanup(cfg, category, confirmed=True):
    return data_lifecycle.cleanup(
        category, confirmed=confirmed, config_root=core.config_dir(),
        components_root=Path(cfg["ocr"]["components_dir"]), cfg=cfg,
    )


@pytest.mark.parametrize("category", ["ocr-cache", "ocr-downloads"])
def test_confirmed_managed_cleanup_preserves_siblings(managed, category, monkeypatch):
    cfg = core.default_config()
    assert Path(cfg["ocr"]["components_dir"]) == managed
    files = {"cache": managed_cache(managed), "downloads": managed_download(managed, monkeypatch)}
    for name in ("runtime", "tessdata", "unrelated"):
        path = managed / name / "nested" / "sentinel"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"synthetic")
        files[name] = path
    child = category.removeprefix("ocr-")
    assert ocr_entry(cfg, category)["cleanup_allowed"]
    for invalid in (False, "false", 1):
        with pytest.raises(ValueError, match="explicit confirmation"):
            cleanup(cfg, category, confirmed=invalid)
    before = {key: file.read_bytes() for key, file in files.items()}
    result = cleanup(cfg, category)
    assert result["removed_files"] == (2 if child == "cache" else 1)
    assert Path(result["target"]) == managed / child
    assert list((managed / child).iterdir()) == []
    assert all(file.read_bytes() == before[key] for key, file in files.items() if key != child)


@pytest.mark.parametrize("name", ["custom", "synthetic-home", "synthetic-drive"])
def test_broad_or_custom_directory_is_never_cleanup_authority(managed, tmp_path, name):
    from nyx_ai_translator.ocr.components import ComponentSpec, download_component

    custom = tmp_path / name
    cfg = core.default_config()
    cfg["ocr"]["components_dir"] = str(custom)
    files = []
    for child in ("Downloads", "cache", "tessdata"):
        item = custom / child / "sentinel"
        item.parent.mkdir(parents=True)
        item.write_bytes(b"private")
        files.append(item)
    for category in ("ocr-cache", "ocr-downloads"):
        entry = ocr_entry(cfg, category)
        assert not entry["cleanup_allowed"] and entry["file_count"] is None
        assert not entry["protected_user_data"]
        with pytest.raises(ValueError, match="OCR cleanup is unavailable"):
            cleanup(cfg, category)
    assert all(item.read_bytes() == b"private" for item in files)
    # Existing models remain readable and verifiable without acquisition.
    settings = OcrSettings.from_mapping(cfg["ocr"])
    assert settings.components_dir == custom
    spec = ComponentSpec("sentinel", "test", "https://example.invalid", 7, source_hash(files[-1]))
    with estimate_guard():
        cached = download_component(spec, settings.components_dir / "tessdata" / spec.name, allow_download=False)
    assert cached.path == files[-1]


@pytest.mark.parametrize("where", ["ancestor", "root", "target", "nested", "hardlink", "alias"])
def test_redirected_or_ambiguous_storage_refused_before_removal(managed, tmp_path, monkeypatch, where):
    cfg = core.default_config()
    other = tmp_path / "private"
    other.mkdir()
    sentinel = other / "sentinel"
    sentinel.write_bytes(b"protected")
    if where == "hardlink":
        (managed / "cache").mkdir(parents=True)
        (managed / "cache" / "linked").hardlink_to(sentinel)
    elif where == "alias":
        managed.mkdir(parents=True)
        link_directory(managed, tmp_path / "alias")
        cfg["ocr"]["components_dir"] = str(tmp_path / "alias")
    else:
        link = {"ancestor": managed.parent, "root": managed, "target": managed / "cache",
                "nested": managed / "cache" / "subdir"}[where]
        link.parent.mkdir(parents=True)
        link_directory(other, link)

    # Guard the managed operation and any direct tree deletion. Keep the real
    # rmtree.avoids_symlink_attacks flag used by the POSIX capability check.
    @wraps(shutil.rmtree)
    def forbidden(*args, **kwargs):
        pytest.fail("unsafe removal")

    monkeypatch.setattr(data_lifecycle.removal, "remove", forbidden)
    monkeypatch.setattr(shutil, "rmtree", forbidden)
    assert not ocr_entry(cfg, "ocr-cache")["cleanup_allowed"]
    with pytest.raises(ValueError, match="OCR cleanup is unavailable"):
        cleanup(cfg, "ocr-cache")
    assert sentinel.read_bytes() == b"protected"


@pytest.mark.parametrize("kind", ["project", "glossary", "translation_memory", "tessdata", "runtime"])
def test_protected_data_inside_managed_cache_blocks_cleanup(managed, kind):
    cfg = core.default_config()
    item = managed / "cache" / "project" / "sentinel"
    item.parent.mkdir(parents=True)
    item.write_bytes(b"private")
    if kind == "project":
        cfg["projects"]["recent"] = [str(item.parent)]
    elif kind in {"tessdata", "runtime"}:
        link_directory(item.parent, managed / kind)
    else:
        cfg["general"][kind] = str(item)
    assert not ocr_entry(cfg, "ocr-cache")["cleanup_allowed"]
    with pytest.raises(ValueError, match="OCR cleanup is unavailable"):
        cleanup(cfg, "ocr-cache")
    assert item.read_bytes() == b"private"


@pytest.mark.parametrize("category", ["ocr-cache", "ocr-downloads"])
def test_ocr_scan_bounds_include_directories_and_refuse_incomplete_checks(managed, category, monkeypatch):
    cfg = core.default_config()
    monkeypatch.setattr(data_lifecycle, "MAX_INVENTORY_FILES", 2)
    folder = managed / category.removeprefix("ocr-")
    if category == "ocr-cache":
        (folder / "pgs" / "ab").mkdir(parents=True)
        sentinel = folder / "extra" / "data"
    else:
        sentinel = managed_download(managed, monkeypatch)
        sentinel.with_name(sentinel.name + ".component.json").write_bytes(b"{}")
    assert ocr_entry(cfg, category)["cleanup_allowed"]
    (folder / "extra").mkdir()
    if category == "ocr-cache":
        sentinel.write_bytes(b"keep")
    before = sentinel.read_bytes()
    checked = []
    check = data_lifecycle._check_ocr_entry

    def count(path, info):
        if path != folder and path.is_relative_to(folder):
            checked.append(path)
        check(path, info)

    monkeypatch.setattr(data_lifecycle, "_check_ocr_entry", count)
    entry = ocr_entry(cfg, category)
    assert len(checked) == 2
    assert not entry["cleanup_allowed"] and not entry["protected_user_data"]
    assert entry["note"] == data_lifecycle.OCR_SCAN_LIMIT and entry["file_count"] is None
    with pytest.raises(ValueError, match="safety scan limit"):
        cleanup(cfg, category)
    assert len(checked) == 4 and sentinel.read_bytes() == before


def test_ocr_refusals_have_localized_explanations():
    locales = Path(core.__file__).parent / "gui" / "static" / "locales"
    for language in ("en", "ar"):
        strings = json.loads((locales / f"{language}.json").read_text(encoding="utf-8"))["strings"]
        for note in (data_lifecycle.OCR_CLEANUP_BLOCKED, data_lifecycle.OCR_SCAN_LIMIT):
            assert strings[note] and (strings[note] == note) == (language == "en")


def test_recheck_after_size_scan_refuses_new_redirect(managed, tmp_path, monkeypatch):
    cfg = core.default_config()
    cache = managed / "cache"
    cache.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    sentinel = other / "private"
    sentinel.write_bytes(b"private")

    scan = data_lifecycle.ownership.scan

    def redirect(*args, **kwargs):
        plan = scan(*args, **kwargs)
        link_directory(other, cache / "redirect")
        return plan

    monkeypatch.setattr(data_lifecycle.ownership, "scan", redirect)
    with pytest.raises(ValueError, match="OCR cleanup is unavailable"):
        cleanup(cfg, "ocr-cache")
    assert sentinel.read_bytes() == b"private"


def test_gui_inventory_and_post_agree_and_recheck_configuration(managed, tmp_path, monkeypatch):
    cfg = core.default_config()
    custom = tmp_path / "custom"
    sentinel = custom / "downloads" / "sentinel"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"private")
    target = managed_download(managed, monkeypatch)
    with estimate_guard():
        app = create_app(config_loader=lambda: cfg)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")

            def inventory_entry():
                response = client.get("/api/data/inventory")
                assert response.status_code == 200
                return next(row for row in response.json()["entries"] if row["id"] == "ocr-downloads")

            assert inventory_entry()["cleanup_allowed"]
            cfg["ocr"]["components_dir"] = str(custom)
            request = {"category": "ocr-downloads", "confirmed": True}
            refused = client.post("/api/data/cleanup", json=request)
            assert refused.status_code == 400
            entry = inventory_entry()
            assert not entry["cleanup_allowed"] and entry["note"] == refused.json()["error"]
            assert sentinel.read_bytes() == b"private" and target.read_bytes() == b"synthetic"
            cfg["ocr"]["components_dir"] = str(managed)
            assert inventory_entry()["cleanup_allowed"]
            assert client.post("/api/data/cleanup", json=request).status_code == 200
            assert not target.exists() and sentinel.read_bytes() == b"private"
