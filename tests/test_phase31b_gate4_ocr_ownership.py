"""Only enrolled OCR storage and exact producer objects can be collected."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core, data_lifecycle as lifecycle
from nyx_ai_translator.ocr import cache, managed, pipeline
from nyx_ai_translator.ocr.config import default_component_dir, MANAGED_NAMESPACE
from nyx_ai_translator.ocr.models import OcrCue, OcrRequest, OcrResult
from nyx_ai_translator.storage import leases
from phase31_support import estimate_guard, FIXTURES
from phase31b_support import isolated_worker, link_directory

KEY = "a" * 64
CACHE = "ocr-cache"
DOWNLOADS = "ocr-downloads"


@pytest.fixture(autouse=True)
def profile(tmp_path, monkeypatch):
    for key in ("LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        parent = tmp_path / key
        parent.mkdir()
        monkeypatch.setenv(key, str(parent))


def row(root, category=CACHE, **general):
    cfg = core.default_config()
    cfg["ocr"]["components_dir"] = str(root)
    cfg["general"].update(general)
    snapshot = lifecycle.inventory(root.parent / "cfg", cfg)
    return next(r for r in snapshot["entries"] if r["id"] == category)


def clean(root, category=CACHE, revision=None, confirmed=True, **general):
    return lifecycle.cleanup(category, confirmed=confirmed, config_root=root.parent / "cfg",
                             components_root=root, cfg={"ocr": {"components_dir": str(root)}, "general": general},
                             revision=revision)


def pair(root):
    folder = managed.cache_folder(root, KEY)
    metadata = folder / f"{KEY}.json"
    subtitle = metadata.with_suffix(".srt")
    source = FIXTURES / "ten.srt"
    result = OcrResult(OcrRequest(source, "eng"), [], "double")
    with leases.lease(managed.resource(root, "cache")):
        cache.save_ocr_cache(result, source, metadata, subtitle)
    return subtitle


def test_custom_cache_preserves_all_original_bytes(tmp_path):
    root = tmp_path / "components"
    original = {}
    for filename in ("Downloads/movie.exe", "cache/notes.json", "runtime/user.exe",
                     "tessdata/eng.traineddata", "mine.srt", "cache/pgs/aa/" + KEY + ".srt"):
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(filename.encode())
        original[path] = sha256(path.read_bytes()).hexdigest()
    assert not row(root)["cleanup_allowed"]
    assert not (root / MANAGED_NAMESPACE).exists()
    text = pair(root)
    entry = row(root)
    assert entry["note"] == lifecycle.OCR_MANAGED and entry["file_count"] == 2
    assert entry["locations"] == [str(root / MANAGED_NAMESPACE / "cache")]
    with pytest.raises(ValueError):
        clean(root, confirmed=False)
    with pytest.raises(ValueError):
        clean(root, revision="different")
    with pytest.raises(ValueError, match="in use"), leases.lease(managed.resource(root, "cache")):
        clean(root)
    assert clean(root, revision=entry["revision"])["removed_files"] == 2
    assert not text.exists() and not text.with_suffix(".json").exists()
    assert {p: sha256(p.read_bytes()).hexdigest() for p in original} == original
    assert pair(root).read_bytes() == (FIXTURES / "ten.srt").read_text(encoding="utf-8").encode()


@pytest.mark.parametrize("damage", ["copied", "root", "child", "receipt", "foreign", "replaced", "changed"])
def test_evidence_cannot_transfer(tmp_path, damage):
    root = tmp_path / "components"
    path = pair(root)
    revision = row(root)["revision"]
    if damage == "copied":
        clone = tmp_path / "clone"
        shutil.copytree(root, clone)
        path = clone / path.relative_to(root)
        root = clone
    elif damage in ("root", "child"):
        folder = root if damage == "root" else root / MANAGED_NAMESPACE / "cache"
        previous = tmp_path / "before"
        folder.rename(previous)
        shutil.copytree(previous, folder)
    elif damage == "receipt":
        proof = managed._record(root / MANAGED_NAMESPACE)
        other = proof.with_suffix(".saved")
        proof.rename(other)
        shutil.copyfile(other, proof)
    elif damage == "foreign":
        path.with_name("mine.srt").write_bytes(b"other")
    elif damage == "changed":
        path.write_bytes(b"hand corrected")
    else:
        path.rename(tmp_path / "original")
        shutil.copyfile(tmp_path / "original", path)
    before = path.read_bytes()
    assert row(root)["cleanup_allowed"] == (damage in {"foreign", "changed", "replaced"})
    with pytest.raises(ValueError):
        clean(root, revision=revision)
    assert path.read_bytes() == before
    if damage in {"foreign", "changed", "replaced"}:
        protected = path.with_name("mine.srt") if damage == "foreign" else path
        expected = protected.read_bytes()
        result = clean(root, revision=row(root)["revision"])
        assert result["status"] == "ok" and result["kept_files"] == 1
        assert result["removed_files"] == (2 if damage == "foreign" else 1)
        assert protected.read_bytes() == expected and not path.with_suffix(".json").exists()


def test_redirect_broad_root_protected_overlap_and_unregistered_namespace(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    redirect = tmp_path / "redirect"
    link_directory(victim, redirect)
    for path in (Path.home(), Path.home().parent, Path("relative"), redirect, redirect / "sub"):
        with pytest.raises((OSError, ValueError)):
            managed.location(path, "cache", create=True)
    assert not list(victim.iterdir())
    (victim / MANAGED_NAMESPACE).mkdir()
    with pytest.raises(ValueError):
        managed.location(victim, "cache", create=True)
    root = tmp_path / "other"
    cfg = {"general": {"project_path": str(root)}}
    with managed.policy(managed.settings({"components_dir": str(root)}, cfg, tmp_path / "cfg")):
        with pytest.raises(ValueError):
            managed.cache_folder(root, KEY)
    assert not root.exists()
    text = pair(root)
    assert not row(root, glossary=str(text))["cleanup_allowed"]
    with pytest.raises(ValueError):
        clean(root, glossary=str(text))
    assert text.exists()


@pytest.mark.parametrize("category", [CACHE, DOWNLOADS])
@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("replace", [False, True, "edit"])
def test_killed_writer_leaves_collectable_evidence(tmp_path, category, custom, replace):
    root = tmp_path / "selected" if custom else default_component_dir()
    child = "cache" if category == CACHE else "downloads"
    script = """
from pathlib import Path
from nyx_ai_translator.ocr import managed, cache, components
from nyx_ai_translator.ocr.models import OcrRequest, OcrResult
from nyx_ai_translator.storage.leases import lease
root = Path(ROOT)
child = CHILD
def pause(path):
    print(path, flush=True)
    sys.stdin.readline()
with lease(managed.resource(root, child)):
    if child == 'cache':
        folder = managed.cache_folder(root, 'a'*64)
        text = folder / ('a'*64 + '.srt')
        publish = managed.publish
        def write(path, data):
            publish(path, data)
            pause(path)
        managed.publish = write
        source = Path(FIXTURE)
        cache.save_ocr_cache(OcrResult(OcrRequest(source, 'eng'), [], 'double'), source,
                             text.with_suffix('.json'), text)
    else:
        folder = managed.location(root, child, create=True)
        class Download:
            sent = False
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, size):
                if self.sent:
                    pause(next(folder.glob('*.part')))
                self.sent = True
                return b'x' * 16384
        spec = components.ComponentSpec('test', '1', 'https://example.invalid', 32768, '0'*64)
        components.download_component(spec, folder / 'test.exe', allow_download=True,
                                      open_url=lambda _: Download())
""".replace("ROOT", repr(str(root))).replace("CHILD", repr(child)).replace(
        "FIXTURE", repr(str((FIXTURES / "ten.srt").resolve())))
    with isolated_worker(tmp_path, script) as worker:
        path = Path(worker.stdout.readline().strip())
        assert path.is_file() and path.stat().st_size > 0
        with pytest.raises(lifecycle.CleanupError, match="in use"):
            clean(root, category)
        worker.kill()
        worker.wait(timeout=15)
    assert row(root, category)["cleanup_allowed"]
    if replace == "edit":
        changed = b"z" * path.stat().st_size
        path.write_bytes(changed)
        with pytest.raises(lifecycle.CleanupError):
            clean(root, category)
        assert path.read_bytes() == changed
    elif replace:
        path.rename(tmp_path / "original")
        shutil.copyfile(tmp_path / "original", path)
        with pytest.raises(lifecycle.CleanupError):
            clean(root, category)
        assert path.exists()
    else:
        assert clean(root, category)["removed_files"] == 1
        assert not path.exists()


@pytest.mark.parametrize("category", [CACHE, DOWNLOADS])
def test_unproven_legacy_leftover_survives(tmp_path, category):
    root = default_component_dir()
    path = (root / "downloads/tesseract-ocr-w64-setup-5.5.0.20241111.exe.part"
            if category == DOWNLOADS else cache.cache_paths(root, KEY)[1])
    path.parent.mkdir(parents=True)
    path.write_bytes(b"unrelated")
    with pytest.raises(lifecycle.CleanupError):
        clean(root, category)
    assert path.read_bytes() == b"unrelated"


@pytest.mark.parametrize("invalid", [
    [], {"cache_schema": 2, "cues": [None]},
    {"cache_schema": 2, "cues": [], "elapsed_seconds": "invalid"},
])
def test_unregistered_cache_miss_does_not_publish_malformed_entry(tmp_path, invalid):
    folder = tmp_path / MANAGED_NAMESPACE / "cache" / "pgs" / KEY[:2]
    folder.mkdir(parents=True)
    metadata, text = folder / f"{KEY}.json", folder / f"{KEY}.srt"
    metadata.write_text(json.dumps(invalid), encoding="utf8")
    text.write_bytes((FIXTURES / "ten.srt").read_bytes())
    output = tmp_path / "output.srt"
    assert cache.load_ocr_cache(OcrRequest(tmp_path / "track.sup", "eng"), metadata, text, output) is None
    assert not output.exists()


@pytest.mark.parametrize("source_kind", ["new", "legacy", "lost-registration", "redirect"])
def test_concurrent_pipeline_and_legacy_read(tmp_path, monkeypatch, source_kind):
    legacy = source_kind == "legacy"
    root = tmp_path / "components"
    source = tmp_path / "track.sup"
    source.write_bytes(b"PG")
    cfg = {"components_dir": str(root), "language": "English", "keep_intermediate": False}
    model = SimpleNamespace(path=tmp_path / "model", sha256="synthetic", spec=SimpleNamespace(name="en"))
    calls = []
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", lambda *a, **k: SimpleNamespace(version="5"))
    monkeypatch.setattr(pipeline, "resolve_language_model", lambda *a, **k: model)
    monkeypatch.setattr(pipeline, "ocr_cache_key", lambda _: KEY)
    monkeypatch.setattr(pipeline, "ocr_timeline", lambda *_: ([], None))
    def recognize_cues(*args, **kwargs):
        import time
        calls.append(1)
        if source_kind == "new":
            time.sleep(0.2)

    monkeypatch.setattr(leases, "WAIT_SECONDS", 0.01)
    monkeypatch.setattr(pipeline, "recognize_rendered_cues", recognize_cues)
    cues = [OcrCue(i, i*2000, i*2000+1000, f"Cue {i}") for i in range(1, 11)]
    monkeypatch.setattr(pipeline, "ocr_results_to_cues", lambda *a: (cues, {}))
    from nyx_ai_translator.ocr.reconstruct import serialize_ocr_srt
    subtitle = serialize_ocr_srt(cues).encode("utf-8")
    result = OcrResult(OcrRequest(source, "eng"), cues, "tesseract", "5", "en", sha256(b"PG").hexdigest())
    payload = dict(result.as_dict(), cache_key=KEY, cache_schema=cache.OCR_CACHE_SCHEMA)
    if source_kind in {"lost-registration", "redirect"}:
        # Simulate moving a registered folder to a machine with no local records.
        original = tmp_path / "previous" / MANAGED_NAMESPACE
        folder = original / "cache" / "pgs" / KEY[:2]
        folder.mkdir(parents=True)
        original_text = folder / f"{KEY}.srt"
        original_text.write_bytes(subtitle)
        original_text.with_suffix(".json").write_text(
            json.dumps(payload), encoding="utf8")
        root.mkdir()
        if source_kind == "redirect":
            link_directory(original, root / MANAGED_NAMESPACE)
        else:
            shutil.copytree(original, root / MANAGED_NAMESPACE)
    if legacy:
        metadata, text = cache.cache_paths(root, KEY)
        metadata.parent.mkdir(parents=True)
        text.write_bytes(subtitle)
        metadata.write_text(json.dumps(payload), encoding="utf8")

    def recognize(i):
        return pipeline.run_native_pgs_ocr(source, tmp_path / f"out{i}.srt", None, cfg)

    with estimate_guard(), ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(recognize, range(3)))
    if source_kind in {"lost-registration", "redirect"}:
        hit = source_kind == "lost-registration"
        assert len(calls) == (0 if hit else 3)
        assert all(result.cache_hit is hit for result in results)
        if hit:
            assert all(r.artifacts["source_srt"].read_bytes() == original_text.read_text(
                encoding="utf-8").encode("utf-8") for r in results)
        with pytest.raises((ValueError, OSError)):
            managed.cache_folder(root, KEY)
        assert not row(root)["cleanup_allowed"]
        with pytest.raises(lifecycle.CleanupError):
            clean(root)
        assert (root / original_text.relative_to(original.parent)).read_bytes() == original_text.read_bytes()
        return
    assert len(calls) == (0 if legacy else 1)
    assert sum(result.cache_hit for result in results) == (3 if legacy else 2)
    assert all(len(r.cues) == 10 for r in results)
    metadata = results[0].artifacts["cache_metadata"]
    before = metadata.read_bytes()
    if not legacy:
        assert b"image_path" not in before and b"source_path" not in before
    if legacy:
        assert not (root / MANAGED_NAMESPACE).exists() and not row(root)["cleanup_allowed"]
    else:
        clean(root)
    assert metadata.exists() is legacy
    if legacy:
        assert metadata.read_bytes() == before and text.exists()


def test_eligible_and_blocked_notes_are_localized():
    locales = Path(core.__file__).parent / "gui/static/locales"
    for language in ("en", "ar"):
        strings = json.loads((locales / f"{language}.json").read_bytes())["strings"]
        for message in (lifecycle.OCR_MANAGED, lifecycle.OCR_CLEANUP_BLOCKED, lifecycle.OCR_EMPTY):
            assert bool(strings[message]) and (strings[message] == message) == (language == "en")


@pytest.mark.parametrize("category", [CACHE, DOWNLOADS])
def test_empty_default_is_distinct_from_unsafe_or_custom(tmp_path, category):
    default = default_component_dir()
    folder = default / category.removeprefix("ocr-")
    for exists in (False, True):
        if exists:
            folder.mkdir(parents=True)
        entry = row(default, category)
        assert entry["note"] == lifecycle.OCR_EMPTY and entry["cleanup_status"] == "empty"
        assert not entry["cleanup_allowed"] and entry["file_count"] == entry["size_bytes"] == 0
        assert folder.exists() == exists
    custom = row(tmp_path / "unknown", category)
    assert custom["note"] == lifecycle.OCR_CLEANUP_BLOCKED
    (folder / "foreign").write_bytes(b"user")
    assert row(default, category)["cleanup_status"] == "blocked"
